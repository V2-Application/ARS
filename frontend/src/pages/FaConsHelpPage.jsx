import HelpPage from '@/components/facons/HelpPage'

const SECTIONS = [
  {
    id: 'what', emoji: '📦', title: 'What this module is',
    lead: 'FA & CONS handles two kinds of non-fashion stock: **FA = Fixed Assets** (project-store fittings — hangers, hard-tags, frames, IT/security hardware) and **CONS = Consumables** (carry bags, price rolls, tags). It decides how much of each to send to each store and tracks it end-to-end.',
    bullets: [
      'Everything is driven by an **MBQ** (Minimum-Buy-Quantity) target per store × reference article.',
      'It runs **separately** from the normal fashion allocation — its own stock, its own pending, its own tables.',
    ],
  },
  {
    id: 'why', emoji: '🎯', title: 'BRD — why it exists (in plain words)',
    lead: 'Project stores and consumables were planned in Excel — slow, inconsistent, and with no record of who changed what or why. This module brings it into ARS.',
    rows: [
      ['One place', 'Upload targets, calculate stock, allocate, and track delivery — all in one module instead of spreadsheets.'],
      ['Accountability', 'Every MBQ change and every allocation action is logged with a reason, the user, and the time.'],
      ['New-store ready', 'For a new (UPC) store, know exactly what fittings/consumables it needs to open, and in what order (older store first).'],
      ['Right split', 'Decide what to send from the warehouse, what to buy, what to hold, and what to pull back — automatically.'],
    ],
  },
  {
    id: 'concepts', emoji: '🔑', title: 'Key words you will see',
    rows: [
      ['MBQ', 'The target quantity a store should have for a reference article.'],
      ['Reference article', 'A group of actual articles (e.g. one hanger type across sizes). Targets are set at this level; the actual article is chosen at allocation.'],
      ['Central vs Local', '**Central** = shipped from the RDC/warehouse (goes through allocation). **Local** = handled at the store. Set per reference article; changeable.'],
      ['UPC vs Old', '**UPC** = a new project store not yet opened. **Old** = an opened/running store. Read automatically from the store master — when a store opens, it becomes Old on its own.'],
      ['Warehouse (MSA) pool', 'Free stock at the DC available to send. Read from ET_MSA_STK per the SLOCs you switch on.'],
      ['Pack size', 'Items ship in whole packs; quantities are rounded to the pack size (minimum 1 pack).'],
    ],
  },
  {
    id: 'screens', emoji: '🧭', title: 'FSD — how each screen works',
    lead: 'The screens follow the natural flow: set up → target → who → allocate → track (in Pending Allocation).',
    rows: [
      ['SLOC Settings', 'Switch on which stock locations count as **store stock** and which count as the **warehouse pool**, separately for FA and CONS.'],
      ['Stock & MSA', 'Calculate and view current stock (store + warehouse), SLOC-wise, per stream.'],
      ['MBQ Master', 'Upload the targets (one sheet: store · ref · qty · remarks). Rows auto-sort into FA vs CONS. Every change needs a reason; a Change-Review tab and per-row history show the full audit.'],
      ['Store Master', 'The stores this module runs for, like the BDC Schedule: set **ACTIVE 1 / 0** per store — one flag for FA and CONS — (and its own CONS days); a store code is **4 characters**; name, RDC, status and opening date come as they are from the store master. **CONS goes to a UPC store only from X days before its opening date** (Allocation › Rules, default 10). CHECK shows stores not added and stores not in the store master; FA NOW / CONS NOW say what a run would do today.'],
      ['Allocation', 'The engine: pick stream + store scope (search stores and MAJ_CATs like Listing), click Run. For each shortfall it sends whole packs from the warehouse, oldest store first, then splits the reference article into actual articles in **whole units** (FA most stock first, CONS least first) — with a manual override. A second person approves; the lines then go to Pending Allocation as session **FACONS-<n>**.'],
      ['Pending (central)', 'Approved FA / CONS lines are in **Pending Allocation** as type **FA** / **CONS** (session **FACONS-…**), managed like APP and GM: see them in **Reconciliation**, make the BDC in **Generate BDC**, record deliveries with **DO entry**, close with **Adhoc Close**, add a line by hand with **Manual Entry** (MBQ-planned ref articles only), undo a step in the **Operations log**. (The FA & CONS Pending Alloc and Gap Report pages were removed on 30-Nov.)'],
    ],
  },
  {
    id: 'flow', emoji: '➡️', title: 'A typical cycle',
    bullets: [
      '**1. Set up** — switch on SLOCs (SLOC Settings) and add the stores with ACTIVE 1 (Store Master).',
      '**2. Targets** — upload the MBQ sheet (MBQ Master), with reasons.',
      '**3. Stock** — calculate stock (Stock & MSA) after the daily stock load.',
      '**4. Allocate** — run Allocation for FA/CONS × UPC/Old/All; adjust the article split if needed; submit, then a person with Approve session approves it.',
      '**5. Track** — approve into Pending Allocation (type FA / CONS), make the BDC in Generate BDC (type FA or CONS — stores ACTIVE 1 on the Store Master), record deliveries with DO entry, close with Adhoc Close. Manual Entry also takes FA / CONS rows (MBQ-planned ref articles only).',
    ],
  },
  {
    id: 'note', emoji: 'ℹ️', title: 'Good to know',
    bullets: [
      'The warehouse pool reads from **ET_MSA_STK**. Until FA/CONS stock is maintained there, Allocation has nothing to send; it sends automatically once that stock exists.',
      'Filters everywhere support **multiple values with commas** (type `a, b, c`) and the column funnels let you tick specific values from a searchable list.',
    ],
  },
]

export default function FaConsHelpPage() {
  return <HelpPage title="FA & CONS · Help" tag="Guide" sections={SECTIONS}
    intro="A plain-language guide to the FA & CONS module — what it does (BRD), the key terms, and how each screen works (FSD)." />
}
