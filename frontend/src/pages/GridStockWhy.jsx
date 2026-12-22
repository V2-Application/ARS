/**
 * Grid Stock Validation — why the last Listing & Alloc run did not send a value's
 * need (backend services/grid_stock_validation.py: why, why_options, why_sizes).
 *
 *   WhyPanel  stores with need by their main reason: one bar of need by area and a
 *             table area · grid / rule behind · reason · stores · need · held back
 *   WhyModal  option by option — one store, or every store that needs the value —
 *             and below it the sizes of the option picked
 *   Hover / WhyCard  the rule and fix of a reason, on hover
 *
 * Labels, areas and the grid behind a rule come from msaAllocReviewReasons.js
 * (shared with MSA vs Alloc Review); OWN_WHY holds the report's own codes.
 */
import { useState, useEffect, useMemo } from 'react'
import { X, Maximize2, Minimize2, Loader2, Layers, ChevronRight } from 'lucide-react'
import toast from 'react-hot-toast'
import { gridStockValidationAPI } from '../services/api'
import { GhTable, fmt, Num, Fig } from '@/components/reports/GhTable'
import { HoverTable, FloatCard } from '@/components/reports/HoverTable'
import { reasonInfo, STAGE_LABEL, AREA_BY, areaOf } from './msaAllocReviewReasons'

// ── labels ──────────────────────────────────────────────────────────────────
// The run's codes are labelled by the MSA vs Alloc review's table; these are the report's own.
export const OWN_WHY = {
  SENT_LAST_RUN: { label: 'Sent in the last run', why: 'The last run shipped or held at least this need at the store. It ran after this grid was built, so the store stock here does not include it yet.', fix: 'Nothing to do — it shows in the stock once the run is approved and the grids are rebuilt.' },
  NO_RDC_STOCK: { label: 'No RDC stock of the value', why: 'The RDC has no stock in this value now (FNL_Q 0 in MSA), and the last run recorded no other reason, so there was nothing to send.', fix: 'Buy or move stock of the value to the RDC.' },
  MJ_NO_NEED: { label: 'MAJ_CAT needs nothing at the store', why: 'The store already holds its MAJ_CAT MBQ (MJ grid need 0). Allocation never sends more than the MAJ_CAT requirement (× the run’s growth %), even when one value is short.', fix: 'Raise the MAJ_CAT display / MBQ for the store, or move CONT% between values if the mix is wrong.' },
  NOT_IN_RUN: { label: 'No option of the value in the run', why: 'The last run had no store × option row in this value for the store: no option of it was in its listing (no MSA stock in its options at the run, or the store × MAJ_CAT is not listed).', fix: 'Check that options of this value have MSA stock and LISTING = 1 for the store.' },
  // one option of a store
  OPT_SENT: { label: 'Sent in the run', why: 'The run shipped or held this option for the store and recorded no rule against the rest.', fix: '' },
  OPT_COVERED: { label: 'No requirement — store holds it', why: 'The option needed nothing at the store in the run (requirement 0): its MBQ is already in the store stock.', fix: 'Nothing to send for this option; the need sits in other options.' },
  OPT_NO_MSA: { label: 'No RDC stock in the option at the run', why: 'The option had no MSA (RDC stock) when the run read it, so there was nothing to send.', fix: 'Buy or move stock of the option to the RDC.' },
  OPT_NOT_SENT: { label: 'Not (fully) sent, no rule recorded', why: 'The option had requirement and stock at the run, but the run wrote no rule for the part not sent (pack rounding, a part fill).', fix: 'Read the size rows (what the run wrote).' },
  OPT_TARGET_MET: { label: 'Allocator sent its full size target', why: 'The allocator sent every size of the option its full target for the store; the listing’s requirement over the I_ROD rounds (OPT_REQ_ROD) was higher — size shares and rounding make the size targets add up to less.', fix: 'Nothing held it back; check the size curve and I_ROD if the store should get more.' },
  // one size
  SENT: { label: 'Sent', why: 'The size was shipped or held for the store in the run.', fix: '' },
  NO_REQ_LEFT: { label: 'No requirement', why: 'The store needed nothing of this size in the run (SZ_REQ 0).', fix: '' },
  SZ_NOT_IN_RUN: { label: 'Not in the run — stock now', why: 'The size has RDC stock now, but the run made no row for it: it had no stock when the run read the MSA, or the option was held back before allocation.', fix: 'The next run can use it.' },
  NO_STOCK_SIZE: { label: 'No RDC stock in the size', why: 'No stock of this size at the RDC, now or in the run.', fix: 'Buy or move stock of the size.' },
  SZ_PLAN_NO_ART: { label: 'Planned size, no article', why: 'The MAJ_CAT’s company CONT % plan has this size, but the option has no article (variant) in it — it counts in SIZES and is never free.', fix: 'Create / buy the size, or take it out of the plan.' },
  SZ_NO_STORE_ROW: { label: 'No allocator row for the store', why: 'The run sized this variant for other stores but made no row for this store: the option was held back at the store before allocation (see the store’s reason), or the store did not need it.', fix: 'See the store’s reason in Stores.' },
}
export const WHY_STAGE = { ...STAGE_LABEL, RUN: 'Last run', STOCK: 'RDC stock', STORE: 'Store' }
export const whyInfo = (code) => OWN_WHY[code] || reasonInfo(code)

const SENT_AREA = { k: 'SENT', l: 'Sent in the run', c: '#16a34a', what: 'The run sent it.', act: 'Nothing to do.' }
const OWN_AREA = {
  SENT_LAST_RUN: 'SENT', OPT_SENT: 'SENT', SENT: 'SENT',
  OPT_COVERED: 'COVERED', NO_REQ_LEFT: 'COVERED', MJ_NO_NEED: 'COVERED',
  NO_RDC_STOCK: 'STOCK', OPT_NO_MSA: 'STOCK', NO_STOCK_SIZE: 'STOCK', SZ_NOT_IN_RUN: 'STOCK', SZ_PLAN_NO_ART: 'STOCK',
  NOT_IN_RUN: 'NO_OPTION', OPT_NOT_SENT: 'OTHER', OPT_TARGET_MET: 'OTHER', SZ_NO_STORE_ROW: 'OTHER',
}
/* code → { k, l (area label), c (colour), what, act, grid (grid behind the rule or null) } */
export function whyArea(code) {
  const own = OWN_AREA[code]
  if (own) return { ...(own === 'SENT' ? SENT_AREA : AREA_BY[own]), grid: null }
  const a = areaOf(code)
  return { ...(AREA_BY[a.k] || AREA_BY.OTHER), grid: a.grid }
}

/* ALLOC_REMARKS of a size row in words: "B[TBL.r1.rk16] ship=1 hold=0;" → "TBL round 1, store rank 16: shipped 1" */
export function remarkText(remark) {
  const one = (s) => {
    let m = s.match(/^B\[(\w+)\.r(\d+)\.rk(\d+)\]\s*ship=([\d.]+)\s*hold=([\d.]+)/)
    if (m) return `${m[1]} round ${m[2]}, store rank ${m[3]}: shipped ${fmt(+m[4])}${+m[5] ? `, held ${fmt(+m[5])}` : ''}`
    m = s.match(/^POOL_EMPTY\(FNL_Q=([\d.]+),live_pool=([\d.]+),consumed_prior=([\d.]+)\)/)
    if (m) return `RDC had ${fmt(+m[1])}; stores ranked above took ${fmt(+m[3])}, ${fmt(+m[2])} left at this store’s turn`
    m = s.match(/^R07_SIZE_RATIO_LIVE\(sizes_with_pool=(\d+)\/(\d+),ratio=([\d.]+),thr=([\d.]+),min=(\d+)\)/)
    if (m) return `${m[1]} of ${m[2]} sizes still had RDC stock at its turn (${Math.round(+m[3] * 100)}%, needs ${Math.round(+m[4] * 100)}%${+m[5] ? ` and ${m[5]} sizes` : ''})`
    if (/^SZ_NOT_IN_PLAN\(/.test(s)) return 'size not in the store’s size plan (0%), so it was never sent'
    m = s.match(/^R07_SIZE_CONT_LIVE\(share=(\d+)%,thr=([\d.]+)%,stock=([\d.]+),base=([\d.]+),sizes_now=(\d+)\/(\d+),ran_out=([^,]*),never_in_wh=([^)]*)\)/)
    if (m) {
      const list = (x) => x.split('|').filter(Boolean).join(', ')
      return `sizes still in the RDC at its turn cover ${m[1]}% of the store's size curve (needs ${m[2]}%; ${m[5]} of ${m[6]} sizes)`
        + (m[7] ? ` · ran out in the run: ${list(m[7])}` : '')
        + (m[8] ? ` · not in the RDC: ${list(m[8])}` : '')
    }
    return s
  }
  return String(remark || '').split(';').map(s => s.trim()).filter(Boolean).map(one).join(' · ')
}

/* One option's reason with its figures, in a line */
function optLine(o) {
  const base = String(o.CODE || '').split(' + ')[0].split(' ')[0]
  const a = whyArea(o.CODE)
  const sizes = o.VAR ? `stock in ${fmt(o.VAR_FNL ?? 0)} of ${fmt(o.VAR)} sizes at the run` : ''
  if (a.k === 'SIZE') return sizes || a.l
  if (base === 'NO_POOL_MSA' || base === 'SKIP_MSA_EXHAUSTED') return 'sizes ran out at the RDC before this store’s turn'
  if (a.k === 'PRIMARY') return `primary grid ${a.grid || 'MERGE_RNG_SEG / MJ'} has no need left at the store`
  if (a.k === 'SEC_GRID') return `${a.grid || 'a secondary grid'} at its cap (or no plan) at the store`
  if (a.k === 'BUDGET') return 'the store’s MAJ_CAT budget for the run was used by other options'
  if (o.CODE === 'OPT_SENT') return `sent ${fmt(o.SENT)}`
  return a.what?.split('. ')[0] || ''
}

// ── RDC stock of a variant: at the run, left, now — and why it did not go ──
const STOCK_TIP = {
  POOL: 'RDC AT RUN — the free RDC stock of the variant when the run started (FNL_Q on the run rows: the MSA the run read, stock less pending allocation). Every store row carries the same pool.',
  TURN: 'LEFT AT ITS TURN — what the pool still had after this store drew (FNL_Q_REM on its row). 0 = stores ranked above (and this store) took it all; above 0 while held back = a rule stopped it, not stock.',
  END: 'LEFT AT RUN END — what the pool had when the run finished (the lowest FNL_Q_REM over every store’s row).',
  NOW: 'RDC NOW (FREE) — FNL_Q in the latest MSA = RDC stock now − pending allocation. When that MSA was worked out after the run, what the run sent is already pending and stock received since is in.',
}

/* A new option's size check against the stock free now, with the run's own settings:
   stock in at least Stock % of its sizes and in at least Min sizes (TBL_SIZE_LT_60). */
export function sizeGate(variants, opt, settings) {
  const sizes = new Set(variants.map(v => v.SZ).filter(Boolean))
  const free = [...new Set(variants.filter(v => v.NOW > 0 && v.SZ).map(v => v.SZ))]
  const total = Math.max(opt?.VAR || 0, sizes.size)
  const pct = settings?.stock_threshold_pct ?? 0.6
  const min = settings?.min_size_count ?? 3
  return { free, n: free.length, total, pct, min, pass: total > 0 && free.length / total >= pct && free.length >= min }
}

/* The variant's story in a line: what happened in the run, then whether stock is free now and why it still did not go. */
export function stockStory(s, { all, msa, opt, gate }) {
  const where = all ? 'at the run end' : 'at its turn'
  const left = all ? s.END : s.TURN
  const rule = whyInfo(s.CODE).label
  const optOut = opt && !(opt.IN_ALLOC > 0) && opt.STAGE === 'LISTING'      // never reached the allocator
  const gated = opt && opt.STAGE === 'LISTING'                                 // the listing held the option back
  let t
  switch (s.NOTE) {
    case 'SENT': t = `Sent ${fmt(s.SENT)}.`; break
    case 'NO_NEED': t = `No requirement: store stock ${fmt(s.SZ_STK)} covers the size MBQ ${fmt(s.SZ_MBQ)}${s.I_ROD > 1 ? ` × I_ROD ${fmt(s.I_ROD)}` : ''}.`; break
    case 'RULE_WITH_STOCK': t = `The RDC still had ${fmt(left)} ${where} — “${rule}” stopped it, not stock.`; break
    case 'RAN_OUT': t = `The RDC had ${fmt(s.POOL)} when the run started; stores ranked above took it all (0 left ${where}).`; break
    case 'NO_STOCK_AT_RUN': t = 'No free RDC stock of it when the run started.'; break
    case 'NOT_IN_RUN': t = optOut ? `No allocator row: the option was held back before allocation (“${whyInfo(opt.CODE).label}”).`
      : 'No allocator row: no free RDC stock of it when the run started.'; break
    case 'NO_STOCK': t = 'No RDC stock of it, then or now.'; break
    default: t = `Held back: ${rule}.`
  }
  const short = s.HELD > 0 || s.NOTE === 'NOT_IN_RUN'
  if (short && s.NOW > 0 && gated) {
    // the option itself was held back before allocation: free stock alone does not send it
    const g = whyArea(opt.CODE).k === 'SIZE' && gate
    t += g
      ? ` ${fmt(s.NOW)} free now, but the option was held back before allocation (“${whyInfo(opt.CODE).label}”): ${fmt(g.n)} of ${fmt(g.total)} sizes have free stock now`
        + ` (needs ${Math.round(g.pct * 100)}%${g.min ? ` and ${g.min} sizes` : ''}) — ${g.pass ? 'it would pass now; the next run can send it' : 'still too few, so the next run holds it back again'}.`
      : ` ${fmt(s.NOW)} free now, but the option was held back before allocation (“${whyInfo(opt.CODE).label}”) — the next run does the same unless that changes.`
  } else if (short && s.NOW > 0) {
    t += s.NOTE === 'RULE_WITH_STOCK' || (s.NOTE === 'NOT_IN_RUN' && optOut)
      ? ` ${fmt(s.NOW)} free now — the next run meets the same rule unless it is fixed.`
      : ` ${fmt(s.NOW)} free now${msa?.AFTER_RUN ? ` — received or freed after the run (MSA ${msa.AT})` : ''}; the next run can send it.`
  } else if (short && s.STK_NOW > 0) {
    t += ` The RDC holds ${fmt(s.STK_NOW)} now, but ${fmt(s.PEND_NOW)} of it is pending allocation, so none is free.`
  } else if (short && s.NOTE !== 'NO_STOCK') {
    t += ' None at the RDC now either.'
  }
  return t
}

function StockKey({ msa, all, nowNotSent, story, gate, opt }) {
  const sizeHeld = opt && opt.STAGE === 'LISTING' && whyArea(opt.CODE).k === 'SIZE'
  return (
    <div className="rounded border border-amber-200 bg-amber-50/60 px-2.5 py-1.5 text-[11px] text-gray-700 space-y-1">
      {sizeHeld && gate && (
        <div>
          <b>Size check of the option now:</b> free RDC stock in {fmt(gate.n)} of {fmt(gate.total)} sizes{gate.free.length ? ` (${gate.free.join(', ')})` : ''};
          the run’s rule needs {Math.round(gate.pct * 100)}% of the sizes{gate.min ? ` and at least ${gate.min}` : ''} —{' '}
          <b className={gate.pass ? 'text-emerald-700' : 'text-rose-700'}>{gate.pass ? 'it would pass now' : 'still held back'}</b>.
        </div>
      )}
      <div>
        <b>RDC at run</b> = free RDC stock when the run started (FNL_Q) ·{' '}
        {!all && <><b>left at its turn</b> = what the pool still had after this store drew (0 = taken by stores ranked above) · </>}
        <b>left at run end</b> = what the whole run left ·{' '}
        <b>RDC now (free)</b> = the latest MSA: RDC stock − pending allocation
        {msa && <> — MSA {msa.SEQ}, worked out {msa.AT || '?'}{msa.AFTER_RUN
          ? ', after the run: what the run sent is already pending, stock received since is in'
          : ', before the run: the stock the run read'}</>}.
      </div>
      {nowNotSent.length > 0 ? (
        <div>
          <b className="text-rose-700">Free at the RDC now, but not sent:</b>
          {nowNotSent.slice(0, 6).map(s => (
            <span key={s.VAR_ART} className="block pl-2">· <b>{s.SZ ?? '—'}</b> <span className="font-mono text-[10px] text-gray-500">{s.VAR_ART}</span> — {story(s)}</span>
          ))}
          {nowNotSent.length > 6 && <span className="block pl-2 text-gray-500">+{nowNotSent.length - 6} more in the table</span>}
        </div>
      ) : <div className="text-gray-500">No variant the run held back has free RDC stock now.</div>}
    </div>
  )
}

// ── hover cards ─────────────────────────────────────────────────────────────
// a hover card in a fixed layer, so a table's scroll box or the modal does not clip it; FloatCard
// widens / moves its white box to hold the whole card (never see-through text over the page)
export function Hover({ children, card, width = 340, className = '', onClick }) {
  const [at, setAt] = useState(null)
  return (
    <span className={className} onClick={onClick}
      onMouseEnter={e => { const b = e.currentTarget.getBoundingClientRect(); setAt({ x: b.left, y: b.bottom, top: b.top }) }}
      onMouseLeave={() => setAt(null)}>
      {children}
      {at && <FloatCard at={at} width={width}>{card}</FloatCard>}
    </span>
  )
}

// wrap: the label may break onto two lines (inside a hover card); in table cells it stays on one line
function AreaChip({ code, wrap = false }) {
  const a = whyArea(code)
  return (
    <span className={`inline-flex items-center gap-1 ${wrap ? 'flex-wrap' : 'whitespace-nowrap'}`}>
      <span className="w-2 h-2 rounded-full shrink-0" style={{ background: a.c }} />
      <span>{a.l}</span>
      {a.grid && <span className="px-1 rounded bg-slate-100 text-slate-700 font-mono text-[10px]">{a.grid}</span>}
    </span>
  )
}

// reasons with their figures — a table, as every hover card (Table Standard 7.3)
function ReasonList({ title, rows, unit = 'stores' }) {
  if (!rows?.length) return null
  const qty = rows.some(x => x.QTY != null), st = rows.some(x => x.STORES != null), op = rows.some(x => x.OPTS != null)
  return (
    <HoverTable className="pt-1.5" title={<span className="text-[10px] uppercase tracking-wide text-gray-500">{title}</span>}
      head={['REASON', ...(qty ? ['HELD'] : []), ...(st ? [unit.toUpperCase() || 'STORES'] : []), ...(op ? ['OPTIONS'] : [])]}
      align={['left', 'right', 'right', 'right']}
      rows={rows.slice(0, 8).map(x => [<span key="r"><AreaDot code={x.CODE} />{whyInfo(x.CODE).label}</span>,
        ...(qty ? [<Fig key="q" v={x.QTY} />] : []), ...(st ? [x.STORES != null ? fmt(x.STORES) : ''] : []), ...(op ? [x.OPTS != null ? fmt(x.OPTS) : ''] : [])])}
      note={rows.length > 8 ? `+ ${rows.length - 8} more` : null} />
  )
}
const AreaDot = ({ code }) => <span className="inline-block w-1.5 h-1.5 rounded-full mr-1 align-middle" style={{ background: whyArea(code).c }} />

export function WhyCard({ code, stage, w, run, extra, hint }) {
  const i = whyInfo(code)
  const a = whyArea(code)
  // a table, as every hover card (Table Standard 7.3)
  return (
    <>
      <HoverTable
        title={<span className="flex items-start justify-between gap-2">
          <span className="font-semibold text-gray-900 text-[13px]">{i.label}</span>
          {stage && <span className="shrink-0 px-1.5 rounded bg-gray-100 text-[10px] font-normal text-gray-600">{WHY_STAGE[stage] || stage}</span>}
        </span>}
        rows={[
          ['Code', <span key="c" className="flex flex-wrap items-center gap-x-2 gap-y-0.5"><span className="font-mono text-gray-500 [overflow-wrap:anywhere]">{code}</span><AreaChip code={code} wrap /></span>],
          ['Why', <span key="w" className="whitespace-pre-line">{i.why}</span>],
          ...(i.fix ? [['Fix', i.fix]] : []),
          ...(a.grid ? [['Grid behind', `${a.grid} — ${a.what}`]] : []),
          ...(w ? [
            ['Last run', <span key="l">Need <Fig v={w.NEED} /> · sent <Fig v={w.SHIP} />{w.HOLD ? ` + held ${fmt(w.HOLD)}` : ''}</span>],
            ['Options of the value', <span key="o"><Fig v={w.LISTED} /> listed of <Fig v={w.LIST_OPTS} /> · <Fig v={w.ALLOC_OPTS} /> in allocation</span>],
          ] : []),
        ]} />
      {w && <ReasonList title="Held back in the run (option requirement)" rows={w.REASONS?.map(x => ({ ...x, STORES: null }))} />}
      {extra}
      {run && <span className="block text-[10px] text-gray-400 mt-1.5">Last run {run.SESSION_ID} · started {run.STARTED_AT}</span>}
      {hint && <span className="block text-[10px] text-indigo-600 mt-1">{hint}</span>}
    </>
  )
}

// ── the stores with need, by main reason ────────────────────────────────────
function NeedBar({ parts, total, height = 'h-3' }) {
  return (
    <div className={`flex w-full ${height} rounded overflow-hidden bg-gray-100`}>
      {parts.filter(p => p.v > 0).map(p => (
        <div key={p.k} style={{ width: `${(p.v / (total || 1)) * 100}%`, background: p.c }} title={`${p.l}: ${fmt(p.v)} (${Math.round((p.v / (total || 1)) * 100)}%)`} />
      ))}
    </div>
  )
}

function byArea(items, val) {
  const m = {}
  items.forEach(x => {
    const a = whyArea(x.code)
    const b = m[a.k] || (m[a.k] = { k: a.k, l: a.l, c: a.c, v: 0, n: 0, grids: new Set() })
    b.v += val(x)
    b.n += x.n || 0
    if (a.grid) b.grids.add(a.grid)
  })
  return Object.values(m).sort((a, b) => b.v - a.v)
}

export function WhyPanel({ why, col, v, whyF, setWhyF, onOpen }) {
  const total = useMemo(() => why.rows.reduce((s, r) => s + (r.NEED || 0), 0), [why])
  const sent = useMemo(() => why.rows.reduce((s, r) => s + (r.SHIP || 0) + (r.HOLD || 0), 0), [why])
  const held = useMemo(() => Object.fromEntries((why.held || []).map(h => [h.CODE, h])), [why])
  const areas = useMemo(() => byArea(why.summary.map(b => ({ code: b.WHY, n: b.STORES, need: b.NEED })), x => x.need), [why])
  const main = new Set(why.summary.map(b => b.WHY))
  const others = (why.held || []).filter(h => !main.has(h.CODE))
  return (
    <div className="rounded border border-gray-200 bg-slate-50 px-2.5 py-2 space-y-1.5">
      <div className="flex flex-wrap items-center gap-2 text-[11px] text-gray-600">
        <span className="font-semibold text-gray-800 text-xs">Why not sent</span>
        <span>{fmt(why.rows.length)} store{why.rows.length === 1 ? '' : 's'} need {col} {v}: need <Fig v={total} />, the run sent <Fig v={sent} /></span>
        {why.run
          ? <span>· last run <span className="font-mono">{why.run.SESSION_ID}</span> (started {why.run.STARTED_AT}{why.run.AFTER_GRID ? ', after this grid was built' : ', before this grid was built — what it sent is already in the stock'})</span>
          : <span>· no Listing &amp; Alloc run found</span>}
        <div className="flex-1" />
        {why.run && why.rows.length > 0 && (
          <button onClick={() => onOpen(null)} className="flex items-center gap-1 px-2 py-0.5 rounded border border-indigo-300 bg-white text-indigo-700 font-semibold hover:bg-indigo-50"
            title="Option by option for every store that needs the value, and the sizes of an option below">
            <Layers size={12} /> Options &amp; sizes <ChevronRight size={12} />
          </button>
        )}
      </div>
      {areas.length > 0 && (
        <div className="space-y-1">
          <NeedBar parts={areas} total={total} />
          <div className="flex flex-wrap gap-x-3 gap-y-0.5 text-[11px] text-gray-600">
            {areas.map(a => (
              <span key={a.k} className="inline-flex items-center gap-1">
                <span className="w-2 h-2 rounded-full" style={{ background: a.c }} />
                <span className="font-semibold text-gray-800">{a.l}</span>
                {a.grids.size > 0 && <span className="font-mono text-[10px] text-slate-600">{[...a.grids].join(', ')}</span>}
                <span>{Math.round((a.v / (total || 1)) * 100)}% · {fmt(a.n)} store{a.n === 1 ? '' : 's'}</span>
              </span>
            ))}
          </div>
        </div>
      )}
      {why.summary.length > 0 && (
        <div className="overflow-auto max-h-56 rounded border border-gray-200 bg-white">
          <table className="w-full text-[11px]">
            <thead className="sticky top-0 bg-slate-100 text-gray-600 text-[10px] uppercase">
              <tr>
                <th className="text-left px-2 py-1">Main reason (click = its stores)</th>
                <th className="text-left px-2 py-1">Area · grid / rule behind</th>
                <th className="text-left px-2 py-1">Stage</th>
                <th className="text-right px-2 py-1">Stores</th>
                <th className="text-right px-2 py-1">Need</th>
                <th className="text-left px-2 py-1 w-32">Share of need</th>
                <th className="text-right px-2 py-1" title="Option requirement this rule held back in the run, over every store with need (also where it was not the main reason)">Held back · stores</th>
                <th className="text-left px-2 py-1">Fix</th>
              </tr>
            </thead>
            <tbody>
              {why.summary.map(b => {
                const i = whyInfo(b.WHY)
                const a = whyArea(b.WHY)
                const h = held[b.WHY]
                const share = b.NEED / (total || 1)
                return (
                  <tr key={b.WHY} onClick={() => setWhyF(f => (f === b.WHY ? '' : b.WHY))}
                    className={`border-t border-gray-100 cursor-pointer hover:bg-indigo-50/50 ${whyF === b.WHY ? 'bg-indigo-50' : ''}`}>
                    <td className="px-2 py-1">
                      <Hover card={<WhyCard code={b.WHY} stage={b.STAGE} run={why.run} />}>
                        <span className={`font-semibold ${b.WHY === 'SENT_LAST_RUN' ? 'text-emerald-700' : 'text-gray-800'} cursor-help`}>{i.label}</span>
                      </Hover>
                    </td>
                    <td className="px-2 py-1"><AreaChip code={b.WHY} /></td>
                    <td className="px-2 py-1 text-gray-500 whitespace-nowrap">{WHY_STAGE[b.STAGE] || b.STAGE}</td>
                    <td className="px-2 py-1 text-right tabular-nums"><Fig v={b.STORES} /></td>
                    <td className="px-2 py-1 text-right tabular-nums font-semibold"><Fig v={b.NEED} /></td>
                    <td className="px-2 py-1">
                      <div className="flex items-center gap-1">
                        <div className="flex-1 h-2 rounded bg-gray-100 overflow-hidden"><div className="h-full" style={{ width: `${share * 100}%`, background: a.c }} /></div>
                        <span className="w-8 text-right tabular-nums text-gray-500">{Math.round(share * 100)}%</span>
                      </div>
                    </td>
                    <td className="px-2 py-1 text-right tabular-nums text-gray-600">{h ? <><Fig v={h.QTY} /> · {fmt(h.STORES)}</> : ''}</td>
                    <td className="px-2 py-1 text-gray-600 max-w-[340px] truncate" title={i.fix || a.act}>{i.fix || a.act}</td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        </div>
      )}
      {others.length > 0 && (
        <div className="text-[11px] text-gray-500">
          <span className="font-semibold text-gray-600">Also held back, not a store’s main reason: </span>
          {others.slice(0, 6).map((h, j) => (
            <Hover key={h.CODE} card={<WhyCard code={h.CODE} stage={h.STAGE} run={why.run} />}>
              <span className="cursor-help">{j ? ' · ' : ''}<AreaDot code={h.CODE} />{whyInfo(h.CODE).label} <Fig v={h.QTY} /> ({fmt(h.STORES)} st)</span>
            </Hover>
          ))}
        </div>
      )}
    </div>
  )
}

// ── option by option, then size by size ─────────────────────────────────────
// access: export-open — the window's GhTables show CSV only on can(page, 'EXPORT') (exportPage)
const MAX_KEY = 'gridStockValidation.whyMax'

export function WhyModal({ params, st, col, v, why, onClose, prefs, page }) {
  const [data, setData] = useState(null)
  const [pick, setPick] = useState(null)
  const [sizes, setSizes] = useState(null)
  const [max, setMax] = useState(() => { try { return localStorage.getItem(MAX_KEY) === '1' } catch { return false } })
  useEffect(() => { try { localStorage.setItem(MAX_KEY, max ? '1' : '0') } catch { /* private window */ } }, [max])
  // Esc closes this window only, not the store window under it
  useEffect(() => {
    const onKey = (e) => { if (e.key === 'Escape') { e.stopPropagation(); onClose() } }
    window.addEventListener('keydown', onKey, true)
    return () => window.removeEventListener('keydown', onKey, true)
  }, [onClose])
  const q = useMemo(() => ({ ...params, ...(st ? { st_cd: st } : {}) }), [params, st])
  useEffect(() => {
    setData(null); setPick(null)
    gridStockValidationAPI.whyOptions(q).then(r => {
      const d = r.data?.data || { options: [] }
      setData(d)
      setPick(d.options.find(o => o.HELD > 0) || d.options[0] || null)
    }).catch(e => { toast.error(e?.response?.data?.detail || 'Could not read the options'); setData({ options: [], failed: true }) })
  }, [q])
  useEffect(() => {
    setSizes(null)
    if (!pick) return
    gridStockValidationAPI.whySizes({ ...q, gen_art: pick.GEN_ART_NUMBER, clr: pick.CLR })
      .then(r => setSizes(r.data?.data || { sizes: [] }))
      .catch(e => { toast.error(e?.response?.data?.detail || 'Could not read the sizes'); setSizes({ sizes: [] }) })
  }, [q, pick])

  const opts = data?.options || []
  const tot = useMemo(() => opts.reduce((s, o) => ({ REQ: s.REQ + o.REQ, SENT: s.SENT + o.SENT, HELD: s.HELD + o.HELD }), { REQ: 0, SENT: 0, HELD: 0 }), [opts])
  const areas = useMemo(() => byArea(opts.filter(o => o.HELD > 0).map(o => ({ code: o.CODE, n: 1, held: o.HELD })), x => x.held), [opts])
  const store = data?.store
  const all = !st
  const optCols = [
    { key: 'OPTION', label: 'OPTION', value: o => `${o.GEN_ART_NUMBER} ${o.CLR}`,
      render: o => <span className="font-semibold text-gray-800 whitespace-nowrap">{o.GEN_ART_NUMBER} · {o.CLR}</span> },
    { key: 'DESC', label: 'DESCRIPTION', w: 200 },
    { key: 'OPT_TYPE', label: 'TYPE', tip: 'RL = running line, TBC / TBL = new options (to be continued / listed)' },
    { key: 'MSA', label: 'RDC STOCK AT RUN', align: 'right', tip: 'MSA_FNL_Q of the option when the run read it (Σ over the RDCs of these stores)' },
    { key: 'VAR_FNL', label: 'SIZES WITH STOCK', align: 'right', tip: 'Sizes with RDC stock / sizes of the option, as the listing counted them (VAR_FNL_COUNT / VAR_COUNT)',
      value: o => (o.VAR ? (o.VAR_FNL || 0) / o.VAR : null),
      render: o => (o.VAR ? <span className={(o.VAR_FNL || 0) / o.VAR < 0.6 ? 'font-semibold text-blue-700' : ''}>{fmt(o.VAR_FNL || 0)} / {fmt(o.VAR)}</span> : '') },
    ...(all ? [{ key: 'STORES', label: 'STORES', align: 'right', tip: 'Stores with need that had the option in the run' },
      { key: 'STORES_HELD', label: 'STORES HELD BACK', align: 'right', tip: 'Of those, stores where a rule held back some of its requirement' }] : []),
    { key: 'LISTED', label: all ? 'LISTED' : 'LISTED', align: all ? 'right' : 'left', tip: all ? 'Stores where the option was listed' : 'Listed for the store (LISTED_FLAG)',
      render: o => (all ? <Num v={o.LISTED} /> : (o.LISTED ? 'Yes' : <span className="text-gray-400">No</span>)) },
    { key: 'OPT_MBQ', label: 'OPT MBQ', align: 'right', tip: `The option’s MBQ at the store (listing OPT_MBQ = display + sale × days)${all ? ', Σ over the stores' : ''}` },
    { key: 'STK', label: 'STORE STOCK', align: 'right', tip: `Store stock of the option incl. pending allocation (STK_TTL)${all ? ', Σ over the stores' : ''}` },
    { key: 'I_ROD', label: 'I_ROD', align: 'right',
      tip: 'Rounds of the option MBQ the store may take (I_ROD): requirement = I_ROD × OPT MBQ − store stock (a new option TBL: its hold-days MBQ + (I_ROD − 1) × OPT MBQ). 1 = one MBQ.',
      render: o => (o.I_ROD == null ? '' : <span className={o.I_ROD > 1 ? 'font-semibold text-indigo-700' : ''}>{fmt(o.I_ROD)}{all && o.IROD_STORES ? <span className="text-gray-400 font-normal"> · {fmt(o.IROD_STORES)} st &gt; 1</span> : ''}</span>) },
    { key: 'REQ_ROD', label: 'REQ (I_ROD)', align: 'right',
      tip: 'OPT_REQ_ROD: I_ROD × OPT MBQ − store stock — what the listing asked for (one round, OPT_REQ, in the hover)',
      render: o => <span title={`One round (OPT_REQ = OPT MBQ − store stock): ${fmt(o.REQ_1)}\nAfter I_ROD (OPT_REQ_ROD): ${fmt(o.REQ_ROD)}`}><Num v={o.REQ_ROD} /></span> },
    { key: 'REQ', label: 'REQ IN RUN', align: 'right', tip: 'Requirement in the run: the option requirement (after I_ROD) when a listing gate held it, else Σ SZ_REQ of its sizes in allocation' },
    { key: 'SENT', label: 'SENT', align: 'right', render: o => <span className={o.SENT > 0 ? 'font-semibold text-emerald-700' : 'text-gray-400'}><Num v={o.SENT} /></span> },
    { key: 'HELD', label: 'HELD BACK', align: 'right', tip: 'Requirement a rule kept from being sent', render: o => <span className={o.HELD > 0 ? 'font-semibold text-rose-700' : 'text-gray-400'}><Num v={o.HELD} /></span> },
    { key: 'CODE', label: 'WHY NOT SENT', w: 220, value: o => whyInfo(o.CODE).label,
      render: o => (
        <Hover className="block truncate cursor-help" card={
          <WhyCard code={o.CODE} stage={o.STAGE} extra={<>
            {all && <ReasonList title="By reason over the stores" rows={o.REASONS} />}
            <ReasonList title="Rules on its sizes in allocation" rows={o.ALLOC_CODES?.filter(x => x.QTY > 0).map(x => ({ ...x, STORES: null }))} />
          </>} />}>
          <AreaDot code={o.CODE} /><span className={o.CODE === 'OPT_SENT' ? 'text-emerald-700' : 'text-gray-800'}>{whyInfo(o.CODE).label}</span>
        </Hover>) },
    { key: 'AREA', label: 'GRID / RULE BEHIND', value: o => { const a = whyArea(o.CODE); return a.grid ? `${a.l} ${a.grid}` : a.l }, render: o => <AreaChip code={o.CODE} /> },
    { key: 'DETAIL', label: 'IN SHORT', w: 260, value: o => optLine(o), render: o => <span className="text-gray-600 truncate block" title={optLine(o)}>{optLine(o)}</span> },
    { key: 'STAGE', label: 'STAGE', value: o => WHY_STAGE[o.STAGE] || o.STAGE },
  ]
  const msa = sizes?.msa
  const set = data?.run?.SETTINGS
  const gate = useMemo(() => (sizes ? sizeGate(sizes.sizes, pick, set) : null), [sizes, pick, set])
  const story = (s) => stockStory(s, { all, msa, opt: pick, gate })
  const pctCell = (v) => (v == null ? '' : `${(v * 100).toFixed(1)}%`)
  const szCols = [
    { key: 'SZ', label: 'SIZE', render: s => <span className={`font-semibold ${s.IS_VALUE ? 'text-indigo-700' : 'text-gray-800'}`}>{s.SZ ?? '—'}</span> },
    { key: 'VAR_ART', label: 'VAR_ART', w: 120, render: s => <span className={`font-mono text-[10px] ${s.IN_RUN ? 'text-gray-700' : 'text-gray-400'}`}>{s.VAR_ART}</span> },
    { key: 'PAK_SZ', label: 'PAK_SZ', align: 'right', tip: 'Pack size: ship quantities round to it (a need under half a pack ships nothing)', render: s => (s.PAK_SZ == null ? '' : fmt(s.PAK_SZ)) },
    { key: 'OPT_MBQ', label: 'OPT MBQ', align: 'right', tip: `The option’s MBQ on the run rows${all ? ' (Σ over the stores that had the variant)' : ''} — the size MBQ is OPT MBQ × the size’s CONT`, render: s => (s.IN_RUN ? <Num v={s.OPT_MBQ} /> : '') },
    { key: 'I_ROD', label: 'I_ROD', align: 'right', tip: 'Rounds of the MBQ the store may take', render: s => (s.I_ROD == null ? '' : fmt(s.I_ROD)) },
    { key: 'CONT_RUN', label: 'CONT % RUN', align: 'right', tip: `The variant’s CONT on the run row — the size curve as allocation used it (a size with two variants splits it by RDC stock)${all ? '; average over the stores' : ''}`, render: s => pctCell(s.CONT_RUN) },
    { key: 'PLAN_CONT', label: 'CONT % PLAN', align: 'right', tip: `The size in Master_CONT_SZ for ${all ? 'the stores (average): each store’s own curve, CO only for a store with none' : 'the store: its own curve, CO only when it has none'} — shown for every variant, also those the run had no row for`,
      render: s => <span title={s.CO_CONT != null ? `CO: ${pctCell(s.CO_CONT)}` : ''}>{pctCell(s.PLAN_CONT)}</span> },
    ...(all ? [{ key: 'STORES', label: 'STORES', align: 'right', tip: 'Stores with need that had the variant in allocation' }] : []),
    { key: 'SZ_MBQ', label: 'SIZE MBQ', align: 'right' },
    { key: 'SZ_STK', label: 'STORE STOCK', align: 'right' },
    { key: 'REQ', label: 'REQ', align: 'right', tip: 'SZ_REQ in the run' },
    { key: 'SENT', label: 'SENT', align: 'right', render: s => <span className={s.SENT > 0 ? 'font-semibold text-emerald-700' : 'text-gray-400'}><Num v={s.SENT} /></span> },
    { key: 'HELD', label: 'HELD BACK', align: 'right', render: s => <span className={s.HELD > 0 ? 'font-semibold text-rose-700' : 'text-gray-400'}><Num v={s.HELD} /></span> },
    { key: 'POOL', label: 'RDC AT RUN', align: 'right', tip: STOCK_TIP.POOL, render: s => (s.POOL == null ? '' : <Num v={s.POOL} />) },
    ...(!all ? [{ key: 'TURN', label: 'LEFT AT ITS TURN', align: 'right', tip: STOCK_TIP.TURN,
      render: s => (s.TURN == null ? '' : <span className={s.TURN === 0 ? 'font-semibold text-amber-700' : ''}><Num v={s.TURN} /></span>) }] : []),
    { key: 'END', label: 'LEFT AT RUN END', align: 'right', tip: STOCK_TIP.END, render: s => (s.END == null ? '' : <span className={s.END === 0 ? 'font-semibold text-amber-700' : ''}><Num v={s.END} /></span>) },
    { key: 'NOW', label: 'RDC NOW (FREE)', align: 'right', tip: STOCK_TIP.NOW,
      render: s => <span className={s.NOW > 0 ? 'font-semibold' : 'text-gray-400'} title={`RDC stock ${fmt(s.STK_NOW)} − pending allocation ${fmt(s.PEND_NOW)} = free ${fmt(s.NOW)}`}><Num v={s.NOW} /></span> },
    { key: 'STK_NOW', label: 'RDC STOCK NOW', align: 'right', tip: 'STK_QTY in the MSA now (before pending allocation)' },
    { key: 'PEND_NOW', label: 'PENDING NOW', align: 'right', tip: 'PEND_QTY in the MSA now: allocated, not yet picked — includes what the last run sent when the MSA was worked out after it' },
    { key: 'CODE', label: 'WHY', w: 190, value: s => whyInfo(s.CODE).label,
      render: s => (
        <Hover className="block truncate cursor-help" card={<WhyCard code={s.CODE} extra={<>
          <span className="block mt-1.5 pt-1.5 border-t border-gray-200 text-gray-700">{story(s)}</span>
          {all && <ReasonList title="By reason over the stores" rows={s.REASONS} />}
        </>} />}>
          <AreaDot code={s.CODE} /><span className={s.CODE === 'SENT' ? 'text-emerald-700' : 'text-gray-800'}>{whyInfo(s.CODE).label}</span>
        </Hover>) },
    { key: 'NOTE', label: 'STOCK — WHY IT DID NOT GO', w: 360, value: s => story(s),
      render: s => <span className="text-gray-700 truncate block" title={story(s)}>{story(s)}</span> },
    ...(!all ? [{ key: 'REMARK', label: 'WHAT THE RUN WROTE', w: 300, value: s => remarkText(s.REMARK),
      render: s => <span className="text-gray-500 truncate block" title={s.REMARK || ''}>{remarkText(s.REMARK)}</span> }] : []),
  ]
  const nowNotSent = (sizes?.sizes || []).filter(s => s.NOW > 0 && (s.HELD > 0 || !s.IN_RUN))
  const pickLine = pick && (
    <>
      <span className="font-semibold text-gray-800">{pick.GEN_ART_NUMBER} · {pick.CLR}</span>
      {pick.DESC && <span className="text-gray-500"> {pick.DESC}</span>}
      <span className="text-gray-600"> — {whyInfo(pick.CODE).label}{optLine(pick) ? `: ${optLine(pick)}` : ''}</span>
    </>
  )
  const mi = store?.WHY ? whyInfo(store.WHY) : null
  return (
    <div className={`fixed inset-0 z-[80] bg-black/30 flex items-center justify-center ${max ? 'p-2' : 'p-4'}`} onClick={onClose}>
      <div className={`bg-white rounded-lg shadow-2xl w-full flex flex-col ${max ? 'h-full' : 'max-w-[1400px] max-h-[94vh]'}`} onClick={e => e.stopPropagation()}>
        <div className="flex flex-wrap items-center gap-2 px-4 py-2.5 border-b border-gray-100 text-xs">
          <Layers size={15} className="text-indigo-600" />
          <span className="font-semibold text-gray-800 text-sm">Why not sent · {params.maj_cat} · {col} {v}</span>
          <span className="px-1.5 py-0.5 rounded bg-indigo-50 text-indigo-700 font-semibold">
            {st ? `Store ${st}` : `${fmt(data?.stores ?? why?.rows?.length ?? 0)} stores with need`}
          </span>
          {params.rdc && <span className="text-gray-500">{params.rdc}</span>}
          {data?.run && <span className="text-gray-400">last run <span className="font-mono">{data.run.SESSION_ID}</span> · {data.run.STARTED_AT}</span>}
          <div className="flex-1" />
          <button onClick={() => setMax(m => !m)} title={max ? 'Back to a window' : 'Full screen'} className="p-1 border border-gray-300 rounded hover:bg-gray-50 text-gray-600">
            {max ? <Minimize2 size={13} /> : <Maximize2 size={13} />}
          </button>
          <button onClick={onClose} title="Close (Esc)"><X size={15} className="text-gray-400" /></button>
        </div>
        <div className="px-4 py-3 overflow-auto text-xs space-y-2.5 flex-1 min-h-0">
          {!data ? (
            <div className="flex items-center gap-2 text-sm text-gray-500 py-8 justify-center"><Loader2 size={16} className="animate-spin" /> Reading the run’s options…</div>
          ) : (
            <>
              <div className="rounded border border-gray-200 bg-slate-50 px-3 py-2 space-y-1.5">
                {st && store ? (
                  <div className="text-gray-700">
                    Store <span className="font-semibold">{st}</span> needs <Fig v={store.NEED} className="font-semibold text-rose-700" /> of {col} {v}; the run sent <Fig v={store.SHIP + store.HOLD} className="font-semibold text-emerald-700" />.
                    {mi && <> Main reason: <span className="font-semibold">{mi.label}</span> ({WHY_STAGE[store.WHY_STAGE] || store.WHY_STAGE}) — {mi.why}{mi.fix && <> <span className="font-semibold">Fix:</span> {mi.fix}</>}</>}
                  </div>
                ) : (
                  <div className="text-gray-700">
                    {fmt(opts.length)} options of {col} {v} in the run for these stores: option requirement <Fig v={tot.REQ} />, sent <Fig v={tot.SENT} className="font-semibold text-emerald-700" />, held back <Fig v={tot.HELD} className="font-semibold text-rose-700" />.
                    <span className="text-gray-500"> Each option asks for its own target (a new option a full display), so the option requirement adds up above the stores’ need of the value (<Fig v={(why?.rows || []).reduce((s, r) => s + (r.NEED || 0), 0)} />); allocation then caps it by the MAJ_CAT requirement.</span>
                  </div>
                )}
                {set && Object.keys(set).length > 0 && (
                  <div className="text-[11px] text-gray-500">
                    {String(set.tbl_size_check || '').toUpperCase() === 'CONT' ? (
                      Number(set.size_cont_threshold) > 0
                        ? <>The run’s settings: size check <b>CONT %</b> — at its turn a new option’s sizes in stock must cover <b>{Math.round(set.size_cont_threshold * 100)}%</b> of the store’s size curve (size count checks off) · </>
                        : <>The run’s settings: size check <b>CONT %</b> at 0 — no size check on new options · </>
                    ) : (
                      <>
                        The run’s settings: {set.tbl_size_check ? <>size check <b>Count</b> — </> : null}new option needs stock in <b>{Math.round((set.stock_threshold_pct ?? 0.6) * 100)}%</b> of its sizes
                        {set.min_size_count ? <> and at least <b>{set.min_size_count}</b> sizes</> : ' (no minimum count)'} ·
                        at its turn <b>{Math.round((set.size_threshold ?? 0.6) * 100)}%</b> of sizes must still have stock ·
                        {!set.tbl_size_check && Number(set.size_cont_threshold) > 0 && <> and they must cover <b>{Math.round(set.size_cont_threshold * 100)}%</b> of the store’s size curve ·</>}
                      </>
                    )}
                    I_ROD in the demand gates <b>{set.use_irod_eligibility === false ? 'off — one round (OPT_REQ_WH ≥ 1)' : 'on (OPT_REQ_ROD ≥ 1)'}</b>
                    {set.mj_req_growth_pct != null && <> · MJ growth <b>{fmt(set.mj_req_growth_pct)}%</b></>}
                  </div>
                )}
                {areas.length > 0 && (
                  <>
                    <div className="text-[10px] font-semibold text-gray-500 uppercase tracking-wide">Held back by reason area (option requirement)</div>
                    <NeedBar parts={areas} total={tot.HELD} height="h-3.5" />
                    <div className="flex flex-wrap gap-x-3 gap-y-0.5 text-[11px] text-gray-600">
                      {areas.map(a => (
                        <span key={a.k} className="inline-flex items-center gap-1">
                          <span className="w-2 h-2 rounded-full" style={{ background: a.c }} />
                          <span className="font-semibold text-gray-800">{a.l}</span>
                          {a.grids.size > 0 && <span className="font-mono text-[10px] text-slate-600">{[...a.grids].join(', ')}</span>}
                          <Fig v={a.v} /> ({Math.round((a.v / (tot.HELD || 1)) * 100)}%) · {fmt(a.n)} option{a.n === 1 ? '' : 's'}
                        </span>
                      ))}
                    </div>
                  </>
                )}
              </div>
              <div className="text-[11px] text-gray-500">Option by option — click an option for its sizes below; hover a reason for the rule, the fix and the grid behind it.</div>
              <GhTable id="why-options" prefsPrefix={prefs} exportPage={page} wrapHeader compact rows={opts} columns={optCols}
                rowKey={o => `${o.GEN_ART_NUMBER}|${o.CLR}`} onRowClick={setPick} stickyFirst
                rowClass={o => (pick && o.GEN_ART_NUMBER === pick.GEN_ART_NUMBER && o.CLR === pick.CLR ? '!bg-indigo-50 ring-1 ring-inset ring-indigo-300' : '')}
                totals={shown => Object.fromEntries(['MSA', 'OPT_MBQ', 'STK', 'REQ_ROD', 'REQ', 'SENT', 'HELD', ...(all ? ['STORES_HELD'] : [])]
                  .map(k => [k, <Num key={k} v={shown.reduce((a, o) => a + (Number(o[k]) || 0), 0)} />]))}
                maxHeight={max ? '38vh' : '30vh'} csvName={`grid_stock_why_options_${params.maj_cat}_${col}_${v}${st ? `_${st}` : ''}`}
                emptyText={data.failed ? 'Could not read the run.' : 'No option of the value for these stores in the run.'} />
              {pick && (
                <div className="space-y-1">
                  <div className="text-[11px] border-t border-gray-200 pt-2">
                    <span className="text-[10px] font-semibold text-gray-500 uppercase tracking-wide mr-1">Variant by variant</span>{pickLine}
                    <div className="text-gray-600 mt-0.5">
                      Option MBQ <Fig v={pick.OPT_MBQ} className="font-semibold" /> · store stock <Fig v={pick.STK} /> · I_ROD <span className="font-semibold">{pick.I_ROD == null ? '—' : fmt(pick.I_ROD)}</span>
                      {' '}→ requirement <Fig v={pick.REQ_ROD} className="font-semibold" /> (I_ROD × MBQ − stock; one round <Fig v={pick.REQ_1} />){all ? ' — Σ over the stores' : ''}
                      {pick.VAR ? <> · sizes with RDC stock at the run <span className="font-semibold">{fmt(pick.VAR_FNL || 0)} of {fmt(pick.VAR)}</span></> : ''}
                    </div>
                  </div>
                  {!sizes ? (
                    <div className="flex items-center gap-2 text-gray-500 py-3"><Loader2 size={14} className="animate-spin" /> Reading the variants…</div>
                  ) : (
                    <>
                      <StockKey msa={msa} all={all} nowNotSent={nowNotSent} story={story} gate={gate} opt={pick} />
                      <GhTable id="why-sizes" prefsPrefix={prefs} exportPage={page} wrapHeader compact rows={sizes.sizes} columns={szCols}
                      rowKey={s => s.VAR_ART} stickyFirst
                      rowClass={s => (s.IS_VALUE ? 'bg-indigo-50/60' : !s.IN_RUN ? 'text-gray-500' : '')}
                      totals={shown => Object.fromEntries(['SZ_MBQ', 'SZ_STK', 'REQ', 'SENT', 'HELD', 'POOL', 'TURN', 'END', 'NOW', 'STK_NOW', 'PEND_NOW']
                        .map(k => [k, <Num key={k} v={shown.reduce((a, s) => a + (Number(s[k]) || 0), 0)} />]))}
                      maxHeight={max ? '34vh' : '28vh'} csvName={`grid_stock_why_variants_${pick.GEN_ART_NUMBER}_${pick.CLR}${st ? `_${st}` : ''}`}
                      emptyText="No variant of the option in the master, the run or the MSA." />
                    </>
                  )}
                </div>
              )}
            </>
          )}
        </div>
      </div>
    </div>
  )
}
