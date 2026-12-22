/**
 * Reports › CONT% Plan — the plan editor and the request window
 * (backend services/cont_plan.py).
 *
 *   PlanEditor    one plan (a store × MAJ_CAT, or CO) for one or more stores: values in %,
 *                 locks, balance to 100% (proportional / remainder on one value / equal
 *                 share; largest remainder keeps the total exact), copy CO, add a value.
 *                 A size curve balances inside each size set (free / letter / numeric /
 *                 age), every set with CONT adding up to 100%. "Add to request" puts it in
 *                 the maker's draft (or the returned request it was opened from).
 *   RequestModal  a request: levels, plans (was / live now / new), out of date, its dated
 *                 changes, the e-mails sent and the log; the maker submits (for good, or for
 *                 a period From–To) / updates to the live plan / withdraws, the approver of
 *                 the next level approves / returns / rejects; a dated change not started is
 *                 cancelled (maker or approver), a running one ended early (approver).
 *                 A big request (more than 300 plans, PAGED) opens as one row per MAJ_CAT (MajCatSummary); a
 *                 MAJ_CAT's plans open in a window on top (MajCatPlans); the out-of-date count comes after it
 *                 opens (2026-12-14: REQ-29, 1.26 L plans, hung the tab).
 */
import { useEffect, useMemo, useState } from 'react'
import { X, Lock, Unlock, Loader2, Scale, Copy, RotateCcw, Plus, Check, Undo2, Ban, RefreshCw, Send, Trash2, Pencil, CalendarClock, Mail, FileSpreadsheet, StopCircle } from 'lucide-react'
import toast from 'react-hot-toast'
import { contPlanAPI } from '../services/api'
import { GhTable, Fig } from '@/components/reports/GhTable'
// access: export-open — the request's MAJ_CAT table is a GhTable with exportPage = PAGE_CONT_PLAN: CSV only with that page's Export right

// ── helpers ──────────────────────────────────────────────────────────────────
const LETTER = /^(\d*X*S|M|\d*X*L|XXS|XXL|XXXL)$/
const NUMERIC = /^\d+(\.\d+)?$/
const AGE = /^\d+(\s*-\s*\d+)?\s*[YM]$/
const FREE = new Set(['A', 'NA', 'FS', 'FREE', 'FREE SIZE', '(BLANK)'])
export const SET_LABEL = { FREE: 'Free size', LETTER: 'Letter sizes', NUMERIC: 'Numeric sizes', AGE: 'Age sizes', OTHER: 'Other sizes', ALL: 'Values' }

/* the size set a size counts in — the same rule as the backend's size_set */
export function sizeSet(v) {
  const s = String(v ?? '').trim().toUpperCase() || '(BLANK)'
  if (FREE.has(s)) return 'FREE'
  if (LETTER.test(s)) return 'LETTER'
  if (NUMERIC.test(s)) return 'NUMERIC'
  if (AGE.test(s)) return 'AGE'
  return 'OTHER'
}

export const pct = (x, dp = 0) => (x == null ? '' : `${(x * 100).toFixed(dp)}%`)
/* a number with dp decimals, or up to 2 when it has more (a plan an upload made 100%: 28.43) */
const exact = (v, dp) => (Math.abs(v - Number(v.toFixed(dp))) < 1e-6 ? v.toFixed(dp) : String(Number(v.toFixed(2))))
export const pctx = (x, dp = 0) => (x == null ? '' : `${exact(x * 100, dp)}%`)
/* a % as typed: up to 2 decimals, none when whole (44, 43.75, 20.7) */
const num = (v) => String(Number(Number(v).toFixed(2)))
const sum = (a) => a.reduce((s, x) => s + x, 0)

/* integers (in steps of 1/scale) adding up to total, closest to raw — largest remainder */
function roundTo(raw, total, scale) {
  const r = raw.map(x => x * scale)
  const fl = r.map(Math.floor)
  let left = Math.round(total * scale) - sum(fl)
  const order = r.map((x, i) => [x - Math.floor(x), i]).sort((a, b) => b[0] - a[0] || a[1] - b[1])
  for (let k = 0; left > 0 && k < order.length; k++, left--) fl[order[k][1]] += 1
  return fl.map(x => x / scale)
}

/* balance one group (all values of a value grid, or one size set) to 100 */
function balanceGroup(vals, idx, fixed, method, target, scale) {
  const free = idx.filter(i => !fixed[i])
  const rest = 100 - sum(idx.filter(i => fixed[i]).map(i => vals[i]))
  if (!free.length) return Math.abs(rest) < 1e-9 ? null : 'Every value of the group is fixed — unlock one so the rest can balance.'
  if (rest < -1e-9) return 'The fixed values already add up to more than 100% — lower one or unlock a value.'
  let raw
  if (method === 'rem' && free.includes(target)) {
    raw = free.map(i => (i === target ? vals[i] + rest - sum(free.map(j => vals[j])) : vals[i]))
  } else if (method === 'eq') {
    const d = (rest - sum(free.map(i => vals[i]))) / free.length
    raw = free.map(i => vals[i] + d)
  } else {
    const base = sum(free.map(i => vals[i]))
    raw = free.map(i => (base > 0 ? (vals[i] * rest) / base : rest / free.length))
  }
  if (raw.some(x => x < -1e-9)) return 'That would push a value below 0% — use Proportional, or lower the value you typed.'
  const r = roundTo(raw, rest, scale)
  free.forEach((i, k) => { vals[i] = r[k] })
  return null
}

// ── the plan editor ──────────────────────────────────────────────────────────
export function PlanEditor({ grid, data, stores, start, reqId, onClose, onSaved }) {
  const size = !!data.size
  const scale = 100                                   // CONT in 0.01% steps (43.75%, 20.71%) — never rounded to whole %
  const co = data.rows.find(r => r.ST_CD === 'CO')?.VALUES || {}
  const first = data.rows.find(r => r.ST_CD === stores[0])
  const live = first && first.KIND !== 'USES_CO' ? first.VALUES : (stores[0] === 'CO' ? co : {})
  const startVals = start || (first?.VALUES || co)
  const [names, setNames] = useState(() => Array.from(new Set([...data.values, ...Object.keys(startVals)])))
  const [vals, setVals] = useState(() => names.map(v => Math.round((startVals[v] || 0) * 100 * scale) / scale))
  const [locked, setLocked] = useState(() => names.map(() => false))
  const [method, setMethod] = useState('prop')
  const [target, setTarget] = useState(0)
  const [auto, setAuto] = useState(true)
  const [note, setNote] = useState(null)
  const [saving, setSaving] = useState(false)
  const [newVal, setNewVal] = useState('')
  const group = (v) => (size ? sizeSet(v) : 'ALL')
  const groups = useMemo(() => {
    const g = {}
    names.forEach((v, i) => { (g[group(v)] = g[group(v)] || []).push(i) })
    return g
  }, [names])                                         // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    const onKey = (e) => { if (e.key === 'Escape') { e.stopPropagation(); onClose() } }
    window.addEventListener('keydown', onKey, true)
    return () => window.removeEventListener('keydown', onKey, true)
  }, [onClose])

  const totals = Object.fromEntries(Object.entries(groups).map(([k, idx]) => [k, sum(idx.map(i => vals[i]))]))
  const used = Object.entries(totals).filter(([, t]) => Math.abs(t) > 1e-9)
  const ok = used.length > 0 && used.every(([, t]) => Math.abs(t - 100) < 0.05) && vals.every(x => x >= 0 && x <= 100)

  const balance = (keep, vs = vals) => {
    const next = vs.slice()
    let err = null
    Object.entries(groups).forEach(([, idx]) => {
      if (keep != null && !idx.includes(keep)) return
      if (keep == null && Math.abs(sum(idx.map(i => next[i]))) < 1e-9) return      // an unused size set stays at 0
      const fixed = next.map((_, i) => locked[i] || i === keep)
      err = balanceGroup(next, idx, fixed, method, Number(target), scale) || err
    })
    setVals(next)
    setNote(err)
  }
  const change = (i, raw) => {
    const v = Math.max(0, Math.min(100, Math.round((Number(raw) || 0) * scale) / scale))
    const next = vals.slice()
    next[i] = v
    if (auto) balance(i, next)
    else { setVals(next); setNote(null) }
  }
  const addValue = () => {
    const v = newVal.trim().toUpperCase()
    if (!v || names.includes(v)) return
    setNames(n => [...n, v]); setVals(x => [...x, 0]); setLocked(l => [...l, false]); setNewVal('')
  }
  const save = async () => {
    setSaving(true)
    try {
      const values = Object.fromEntries(names.map((v, i) => [v, vals[i]]))
      const r = await contPlanAPI.addPlans({ grid, maj_cat: data.maj_cat, stores, values, ...(reqId ? { req_id: reqId } : {}) })
      toast.success(`Added to request REQ-${r.data.data.REQ_ID} (${r.data.data.PLANS} plan${r.data.data.PLANS === 1 ? '' : 's'}) — submit it from My requests`)
      onSaved(r.data.data)
    } catch (e) {
      toast.error(e?.response?.data?.detail || 'Could not add the plan')
    } finally {
      setSaving(false)
    }
  }
  const order = Object.keys(groups)

  return (
    <div className="fixed inset-0 z-[80] bg-black/30 flex items-center justify-center p-4" onClick={onClose}>
      <div className="bg-white rounded-lg shadow-2xl w-full max-w-4xl max-h-[92vh] flex flex-col" onClick={e => e.stopPropagation()}>
        <div className="flex flex-wrap items-center gap-2 px-4 py-3 border-b border-gray-100 text-xs">
          <Scale size={15} className="text-indigo-600" />
          <span className="font-semibold text-gray-800 text-sm">Edit plan · {data.maj_cat} · {grid}</span>
          <span className="text-gray-500">{stores.length === 1 ? (stores[0] === 'CO' ? 'National plan (CO) — every store without its own' : `Store ${stores[0]}`) : `Same plan for ${stores.length} stores: ${stores.slice(0, 8).join(', ')}${stores.length > 8 ? ' …' : ''}`}</span>
          {reqId && <span className="px-1.5 py-0.5 rounded bg-amber-50 text-amber-800">into returned request REQ-{reqId}</span>}
          <div className="flex-1" />
          <button onClick={onClose} title="Close (Esc)"><X size={15} className="text-gray-400" /></button>
        </div>
        <div className="px-4 py-3 overflow-auto grid gap-4 md:grid-cols-[1.4fr_1fr] text-xs">
          <div className="space-y-3 min-w-0">
            {order.map(k => (
              <div key={k} className="space-y-1">
                {size && (
                  <div className="flex items-center gap-2 text-[11px]">
                    <span className="font-semibold text-gray-700">{SET_LABEL[k]}</span>
                    <span className={Math.abs(totals[k]) < 1e-9 ? 'text-gray-400' : Math.abs(totals[k] - 100) < 0.05 ? 'text-emerald-700 font-semibold' : 'text-rose-700 font-semibold'}>
                      {Math.abs(totals[k]) < 1e-9 ? 'not used (0%)' : `${num(totals[k])}%`}
                    </span>
                  </div>
                )}
                <div className="grid grid-cols-[110px_minmax(60px,1fr)_70px_28px_52px] gap-x-2 gap-y-1 items-center">
                  {groups[k].map(i => {
                    const v = names[i]
                    const was = (live[v] || 0) * 100
                    const d = vals[i] - was
                    return [
                      <span key={`n${i}`} className="font-mono truncate" title={v}>{v}</span>,
                      <span key={`b${i}`} className="relative h-3 rounded bg-gray-100 overflow-hidden">
                        <span className="absolute inset-y-0 left-0 rounded bg-indigo-500 transition-all" style={{ width: `${Math.min(vals[i], 100)}%` }} />
                        <span className="absolute -top-0.5 -bottom-0.5 w-0.5 bg-gray-500" style={{ left: `calc(${Math.min(was, 100)}% - 1px)` }} title={`Live: ${num(was)}%`} />
                      </span>,
                      <input key={`i${i}`} type="number" min="0" max="100" step={0.01} value={vals[i]}
                        onChange={e => setVals(x => { const y = x.slice(); y[i] = e.target.value === '' ? 0 : Number(e.target.value); return y })}
                        onBlur={e => change(i, e.target.value)} onKeyDown={e => { if (e.key === 'Enter') change(i, e.currentTarget.value) }}
                        className="w-full border border-gray-300 rounded px-1.5 py-0.5 text-right font-mono" aria-label={`${v} %`} />,
                      <button key={`l${i}`} type="button" onClick={() => setLocked(l => l.map((x, j) => (j === i ? !x : x)))}
                        title={locked[i] ? 'Fixed — click to let it balance' : 'Keep this value fixed when balancing'}
                        className={`h-6 rounded border flex items-center justify-center ${locked[i] ? 'border-indigo-400 bg-indigo-50 text-indigo-700' : 'border-gray-300 text-gray-400'}`}>
                        {locked[i] ? <Lock size={11} /> : <Unlock size={11} />}
                      </button>,
                      <span key={`d${i}`} className={`text-right font-mono ${d > 0.004 ? 'text-emerald-700' : d < -0.004 ? 'text-rose-700' : 'text-gray-400'}`}>
                        {Math.abs(d) < 0.005 ? '—' : `${d > 0 ? '+' : ''}${num(d)}`}
                      </span>,
                    ]
                  })}
                </div>
              </div>
            ))}
            <div className="flex items-center gap-1.5 pt-1">
              <input value={newVal} onChange={e => setNewVal(e.target.value)} placeholder="Add a value (e.g. a new FIT)"
                className="border border-gray-300 rounded px-2 py-1 text-xs w-48" onKeyDown={e => { if (e.key === 'Enter') addValue() }} />
              <button type="button" onClick={addValue} className="flex items-center gap-1 px-2 py-1 border border-gray-300 rounded hover:bg-gray-50"><Plus size={12} /> Add</button>
            </div>
            <p className="text-[11px] text-gray-500">The line on each bar is the live plan. Values left at 0% are written as 0, so Grid Builder never tops this plan up from CO.</p>
          </div>
          <div className="space-y-3">
            <div>
              <div className="text-[11px] text-gray-500">{size ? 'Each size set in use' : 'Total of the plan'}</div>
              <div className={`text-3xl font-mono font-semibold ${ok ? 'text-emerald-700' : 'text-rose-700'}`}>
                {size ? (ok ? '100%' : 'Not 100%') : `${num(sum(vals))}%`}
              </div>
            </div>
            <label className="block text-[11px] text-gray-500">When a value changes, the rest balance by
              <select value={method} onChange={e => setMethod(e.target.value)} className="mt-1 w-full border border-gray-300 rounded px-1.5 py-1 text-xs">
                <option value="prop">Proportional to their share (default)</option>
                <option value="rem">Remainder on one value</option>
                <option value="eq">Equal share of the difference</option>
              </select>
            </label>
            {method === 'rem' && (
              <label className="block text-[11px] text-gray-500">Value that takes the remainder
                <select value={target} onChange={e => setTarget(e.target.value)} className="mt-1 w-full border border-gray-300 rounded px-1.5 py-1 text-xs">
                  {names.map((v, i) => <option key={v} value={i}>{v}</option>)}
                </select>
              </label>
            )}
            <label className="flex items-center gap-1.5 text-gray-700"><input type="checkbox" checked={auto} onChange={e => setAuto(e.target.checked)} /> Balance as I type</label>
            <div className="flex flex-wrap gap-1.5">
              <button type="button" onClick={() => balance(null)} className="flex items-center gap-1 px-2.5 py-1.5 rounded bg-indigo-600 text-white font-semibold hover:bg-indigo-700"><Scale size={12} /> Balance to 100%</button>
              {Object.keys(co).length > 0 && stores[0] !== 'CO' && (
                <button type="button" onClick={() => { setVals(names.map(v => Math.round((co[v] || 0) * 100 * scale) / scale)); setLocked(names.map(() => false)); setNote(null) }}
                  className="flex items-center gap-1 px-2.5 py-1.5 rounded border border-gray-300 hover:bg-gray-50"><Copy size={12} /> Copy CO plan</button>
              )}
              <button type="button" onClick={() => { setVals(names.map(v => Math.round((startVals[v] || 0) * 100 * scale) / scale)); setLocked(names.map(() => false)); setNote(null) }}
                className="flex items-center gap-1 px-2.5 py-1.5 rounded border border-gray-300 hover:bg-gray-50"><RotateCcw size={12} /> Start again</button>
            </div>
            {note && <div className="rounded bg-rose-50 text-rose-800 px-2 py-1.5">{note}</div>}
            {!note && (ok
              ? <div className="rounded bg-emerald-50 text-emerald-800 px-2 py-1.5">The plan adds up to 100%{size ? ' in every size set in use' : ''}. Add it to your request; it stays parked until approved.</div>
              : <div className="rounded bg-rose-50 text-rose-800 px-2 py-1.5">{size ? 'A size set in use is not 100%.' : `The plan adds up to ${num(sum(vals))}%.`} Press Balance to 100%, or change a value.</div>)}
            <button type="button" disabled={!ok || saving} onClick={save}
              className="w-full flex items-center justify-center gap-1.5 px-3 py-2 rounded bg-emerald-600 text-white font-semibold hover:bg-emerald-700 disabled:opacity-40">
              {saving ? <Loader2 size={13} className="animate-spin" /> : <Plus size={13} />} Add to {reqId ? `REQ-${reqId}` : 'my request'}
            </button>
          </div>
        </div>
      </div>
    </div>
  )
}

// ── a request ────────────────────────────────────────────────────────────────
const STATUS_TONE = {
  DRAFT: 'bg-gray-100 text-gray-700', PARKED: 'bg-violet-100 text-violet-800', RETURNED: 'bg-amber-100 text-amber-800',
  APPLIED: 'bg-emerald-100 text-emerald-800', SCHEDULED: 'bg-sky-100 text-sky-800', REJECTED: 'bg-rose-100 text-rose-800',
  WITHDRAWN: 'bg-gray-100 text-gray-500',
}
const STATUS_TEXT = { DRAFT: 'Draft', PARKED: 'Parked — waiting for approval', RETURNED: 'Returned to the maker', APPLIED: 'Approved and applied', SCHEDULED: 'Approved — dated change', REJECTED: 'Rejected', WITHDRAWN: 'Withdrawn' }
export const StatusChip = ({ s }) => <span className={`px-1.5 py-0.5 rounded text-[11px] font-semibold whitespace-nowrap ${STATUS_TONE[s] || 'bg-gray-100'}`}>{STATUS_TEXT[s] || s}</span>

// a dated change of one plan (ARS_CONT_PERIOD)
const PERIOD_TONE = {
  PENDING: 'bg-sky-50 text-sky-800', ACTIVE: 'bg-indigo-100 text-indigo-800', PUT_BACK: 'bg-emerald-50 text-emerald-800',
  DONE: 'bg-emerald-50 text-emerald-800', SKIPPED: 'bg-amber-50 text-amber-800', CANCELLED: 'bg-gray-100 text-gray-500',
}
export const PERIOD_TEXT = { PENDING: 'Not started', ACTIVE: 'Running', PUT_BACK: 'Ended — old plan back', DONE: 'Written (no end)', SKIPPED: 'Ended — left as it was', CANCELLED: 'Cancelled' }
export const PeriodChip = ({ s }) => <span className={`px-1.5 py-0.5 rounded text-[11px] font-semibold whitespace-nowrap ${PERIOD_TONE[s] || 'bg-gray-100'}`}>{PERIOD_TEXT[s] || s}</span>
export const kindText = (r) => (r.KIND === 'DATED' ? `${r.VALID_FROM} → ${r.VALID_TO || 'no end'}` : 'For good')
const MAIL_TONE = { SENT: 'text-emerald-700', FAILED: 'text-rose-700', NOT_SENT: 'text-amber-700' }
const today = () => {
  const d = new Date()
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`
}

export function Levels({ r }) {
  const lv = r.LEVELS || []
  if (!lv.length) return <span className="text-gray-400">—</span>
  const a = r.APPROVAL                                   // Settings › Approvals: the set and engine it was sent to
  return (
    <span className="inline-flex flex-wrap gap-1">
      {a && <span title={`Settings › Approvals — row ${a.ROW}: ${a.RULE}`} className="px-1.5 rounded border border-indigo-200 bg-indigo-50 text-indigo-800 text-[10.5px] whitespace-nowrap">Set {a.SET_CODE} · {a.ENGINE_NAME}</span>}
      {lv.map((l, i) => {
        const done = !l.SKIPPED && (i < r.LEVEL_DONE || r.STATUS === 'APPLIED' || r.STATUS === 'SCHEDULED')
        const now = r.STATUS === 'PARKED' && i === r.LEVEL_DONE
        // approvers as Name (mobile): names repeat, mobiles do not
        const who = (l.APPROVERS || []).map(a => a.LABEL).join(', ') || [...(l.USERS || []), ...(l.ROLES || [])].join(', ') || 'anyone with Approve'
        return (
          <span key={l.LEVEL} title={l.SKIPPED ? `Skipped: ${l.SKIPPED}` : `${l.NAME} — ${who} (${(l.WHY || []).join(', ')})`}
            className={`px-1.5 rounded-full border text-[10.5px] whitespace-nowrap ${l.SKIPPED ? 'border-gray-200 text-gray-400 line-through' : done ? 'bg-emerald-50 border-emerald-200 text-emerald-800' : now ? 'bg-amber-50 border-amber-200 text-amber-800' : 'border-gray-200 text-gray-500'}`}>
            {/* the approver mechanism: one approval from any level of the pool */}
            {l.POOL ? `L${l.LEVEL}${l.TO_LEVEL > l.LEVEL ? `–${l.TO_LEVEL}` : ''} · one approval`
              : l.ALL ? `L${l.LEVEL}${l.TO_LEVEL > l.LEVEL ? `–${l.TO_LEVEL}` : ''} · every level` : `L${l.LEVEL} ${l.NAME}`}
            {l.SKIPPED ? ' · skipped' : done ? ' ✓' : now ? ' · waiting' : ''}
          </span>
        )
      })}
    </span>
  )
}

/* the plans of a request as cards: per value was / live now (out of date) / new / change, Edit and Take out (maker) */
function PlanCards({ req, plans, editable, busy, onEditPlan, onRemove, empty }) {
  const d = req
  const dp = d.size ? 1 : 0
  return (
    <div className="space-y-2">
      {plans.map(p => (
          <div key={`${p.ST_CD}|${p.MAJ_CAT}`} className={`rounded border ${p.OUT_OF_DATE ? 'border-rose-300' : 'border-gray-200'}`}>
            <div className="flex flex-wrap items-center gap-2 px-2 py-1.5 bg-gray-50 border-b border-gray-100">
              <span className="font-semibold text-gray-800">{p.ST_CD === 'CO' ? 'CO (national)' : p.ST_CD} · {p.MAJ_CAT}</span>
              <span className="text-gray-500">move up to {p.MAX_MOVE} pts</span>
              {p.OUT_OF_DATE && <span className="px-1.5 rounded bg-rose-100 text-rose-800 font-semibold">Out of date</span>}
              <div className="flex-1" />
              {editable && onEditPlan && (
                <button onClick={() => onEditPlan(req, p)} className="flex items-center gap-1 text-indigo-700 hover:underline"><Pencil size={11} /> Edit</button>
              )}
              {editable && (
                <button disabled={!!busy} onClick={() => onRemove(p)}
                  className="flex items-center gap-1 text-rose-700 hover:underline disabled:opacity-40">{busy === `rm${p.ST_CD}|${p.MAJ_CAT}` ? <Loader2 size={11} className="animate-spin" /> : <Trash2 size={11} />} Take out</button>
              )}
            </div>
            <div className="overflow-x-auto">
              <table className="text-[11.5px] min-w-full">
                <thead><tr className="text-gray-500">
                  <th className="text-left px-2 py-1 font-semibold">VALUE</th><th className="text-right px-2 py-1 font-semibold">WAS</th>
                  {p.OUT_OF_DATE && <th className="text-right px-2 py-1 font-semibold text-rose-700">LIVE NOW</th>}
                  <th className="text-right px-2 py-1 font-semibold">NEW</th><th className="text-right px-2 py-1 font-semibold">CHANGE</th><th className="px-2 py-1 w-48" />
                </tr></thead>
                <tbody>
                  {p.VALUES.map(x => {
                    const ch = (x.NEW - (x.WAS || 0)) * 100
                    return (
                      <tr key={x.VALUE} className="border-t border-gray-100">
                        <td className="px-2 py-0.5 font-mono">{x.VALUE}{d.size ? <span className="text-gray-400"> · {SET_LABEL[sizeSet(x.VALUE)]}</span> : ''}</td>
                        <td className="px-2 py-0.5 text-right font-mono text-gray-500">{x.WAS == null ? 'none' : pctx(x.WAS, dp)}</td>
                        {p.OUT_OF_DATE && <td className="px-2 py-0.5 text-right font-mono text-rose-700">{x.NOW == null ? 'none' : pctx(x.NOW, dp)}</td>}
                        <td className="px-2 py-0.5 text-right font-mono font-semibold">{pctx(x.NEW, dp)}</td>
                        <td className={`px-2 py-0.5 text-right font-mono ${ch > 0.004 ? 'text-emerald-700' : ch < -0.004 ? 'text-rose-700' : 'text-gray-400'}`}>{Math.abs(ch) < 0.005 ? '—' : `${ch > 0 ? '+' : ''}${exact(ch, dp)}`}</td>
                        <td className="px-2 py-0.5">
                          <span className="relative block h-2 rounded bg-gray-100">
                            <span className="absolute inset-y-0 left-0 rounded bg-gray-300" style={{ width: `${Math.min((x.WAS || 0) * 100, 100)}%` }} />
                            <span className="absolute inset-y-0 left-0 rounded bg-indigo-500/80" style={{ width: `${Math.min(x.NEW * 100, 100)}%`, height: '50%', top: '25%' }} />
                          </span>
                        </td>
                      </tr>
                    )
                  })}
                </tbody>
              </table>
            </div>
          </div>
      ))}
      {!plans.length && <div className="text-gray-500">{empty}</div>}
    </div>
  )
}

/* a big request (PAGED, more than 300 plans — REQ-29 had 1.26 L and hung the window, 2026-12-14): one row per MAJ_CAT;
   the MAJ_CAT (or its count of plans / out of date) opens its plans in a window on top. The out-of-date counts come
   after the window opens (one read of the plan table): "checking…" until then. */
function MajCatSummary({ d, stale, onOpen }) {
  const open = d.STATUS === 'DRAFT' || d.STATUS === 'PARKED' || d.STATUS === 'RETURNED'
  const rows = useMemo(() => (d.MAJ_CAT_ROWS || []).map(r => ({ ...r, OUT_OF_DATE: stale ? (stale.BY_MAJ_CAT?.[r.MAJ_CAT] || 0) : null })),
    [d.MAJ_CAT_ROWS, stale])
  const link = (r, v, tone = 'text-indigo-700') => (v > 0
    ? <button onClick={() => onOpen(r.MAJ_CAT)} className={`font-mono hover:underline ${tone}`}><Fig v={v} /></button>
    : <span className="font-mono text-gray-400">0</span>)
  const cols = [
    { key: 'MAJ_CAT', label: 'MAJ_CAT', render: r => <button onClick={() => onOpen(r.MAJ_CAT)} className="font-semibold text-indigo-700 hover:underline">{r.MAJ_CAT}</button> },
    { key: 'PLANS', label: 'PLANS', align: 'right', render: r => link(r, r.PLANS) },
    { key: 'STORES', label: 'STORES', align: 'right', value: r => r.STORES, render: r => <span><Fig v={r.STORES} />{r.HAS_CO ? ' + CO' : ''}</span> },
    { key: 'VALUES', label: 'VALUES', align: 'right' },
    // points of CONT%, 2 decimals: a monthly plan's moves are often a fraction of a point (REQ-36: 0.01 at most)
    { key: 'MAX_MOVE', label: 'BIGGEST MOVE (PTS)', align: 'right', render: r => <Fig v={r.MAX_MOVE} dp={2} /> },
    ...(open ? [{ key: 'OUT_OF_DATE', label: 'OUT OF DATE', align: 'right',
      render: r => (r.OUT_OF_DATE == null ? <span className="text-gray-400 italic">checking…</span> : link(r, r.OUT_OF_DATE, 'text-rose-700 font-semibold')) }] : []),
  ]
  const totals = (shown) => ({ MAJ_CAT: `${shown.length} MAJ_CAT`, PLANS: shown.reduce((s, r) => s + r.PLANS, 0),
    STORES: null, VALUES: shown.reduce((s, r) => s + r.VALUES, 0), MAX_MOVE: Math.max(0, ...shown.map(r => r.MAX_MOVE)),
    ...(open && stale ? { OUT_OF_DATE: shown.reduce((s, r) => s + (r.OUT_OF_DATE || 0), 0) } : {}) })
  return (
    <div className="space-y-1">
      <div className="text-gray-600">A big request — <b><Fig v={d.PLAN_COUNT} /> plans</b> in {rows.length} MAJ_CAT: open a MAJ_CAT to see (and change) its plans.</div>
      <GhTable id="request.majcats" prefsPrefix="contPlan.table." exportPage="PAGE_CONT_PLAN" wrapHeader compact rows={rows} columns={cols}
        rowKey={r => r.MAJ_CAT} totals={totals} maxHeight="45vh" csvName={`cont_plan_REQ-${d.REQ_ID}_majcats`} emptyText="No plans" />
    </div>
  )
}

/* one MAJ_CAT's plans of a big request, in a window on top of the request (back / Esc); Edit and Take out as in a small
   request — Take out reads the request again (onChanged) */
function MajCatPlans({ req, mc, editable, onEditPlan, onBack, onChanged }) {
  const [x, setX] = useState(null)
  const [busy, setBusy] = useState('')
  const [find, setFind] = useState('')
  const [onlyOld, setOnlyOld] = useState(false)
  const load = () => contPlanAPI.requestPlans(req.REQ_ID, mc).then(r => setX(r.data.data))
    .catch(e => { toast.error(e?.response?.data?.detail || 'Could not read the plans'); onBack() })
  useEffect(() => { load() }, [req.REQ_ID, mc])        // eslint-disable-line react-hooks/exhaustive-deps
  const remove = async (p) => {
    setBusy(`rm${p.ST_CD}|${p.MAJ_CAT}`)
    try {
      const r = await contPlanAPI.removePlan(req.REQ_ID, p.ST_CD, p.MAJ_CAT)
      toast.success(r.data.message || 'Taken out')
      onChanged(r.data.data)
      if (x && x.plans.length <= 1) onBack()
      else await load()
    } catch (e) {
      toast.error(e?.response?.data?.detail || 'Could not do that', { duration: 7000 })
    } finally {
      setBusy('')
    }
  }
  const q = find.trim().toUpperCase()
  const shown = (x?.plans || []).filter(p => (!onlyOld || p.OUT_OF_DATE) && (!q || p.ST_CD.toUpperCase().includes(q)))
  return (
    <div className="fixed inset-0 z-[90] bg-black/30 flex items-center justify-center p-4" onClick={onBack}>
      <div className="bg-white rounded-lg shadow-2xl w-full max-w-5xl max-h-[92vh] flex flex-col" onClick={e => e.stopPropagation()}>
        <div className="flex flex-wrap items-center gap-2 px-4 py-3 border-b border-gray-100 text-xs">
          <button onClick={onBack} className="flex items-center gap-1 text-indigo-700 hover:underline" title="Back to the request (Esc)"><Undo2 size={12} /> REQ-{req.REQ_ID}</button>
          <span className="font-semibold text-gray-800 text-sm">{req.GRID} · {mc}</span>
          {x && <span className="text-gray-500">{x.plans.length} plan{x.plans.length === 1 ? '' : 's'}</span>}
          {x?.out_of_date > 0 && <span className="px-1.5 rounded bg-rose-100 text-rose-800 font-semibold">{x.out_of_date} out of date</span>}
          <div className="flex-1" />
          <input value={find} onChange={e => setFind(e.target.value)} placeholder="Find a store" className="border border-gray-300 rounded px-2 py-0.5 w-32" />
          {x?.out_of_date > 0 && <label className="flex items-center gap-1"><input type="checkbox" checked={onlyOld} onChange={e => setOnlyOld(e.target.checked)} /> Only out of date</label>}
          <button onClick={onBack} title="Back (Esc)"><X size={15} className="text-gray-400" /></button>
        </div>
        <div className="px-4 py-3 overflow-auto space-y-2 text-xs">
          {!x ? <div className="flex items-center gap-2 text-gray-500 py-6 justify-center"><Loader2 size={14} className="animate-spin" /> Reading the plans of {mc}…</div> : (
            <>
              {x.plans_hidden > 0 && <div className="text-gray-500">{x.plans_hidden} plan(s) of {mc} are outside your data scope and not shown.</div>}
              <PlanCards req={{ ...req, size: x.size }} plans={shown} editable={editable} busy={busy} onEditPlan={onEditPlan} onRemove={remove}
                empty={x.plans.length ? 'No plan matches.' : `No plans of ${mc} in this request.`} />
            </>
          )}
        </div>
      </div>
    </div>
  )
}

export function RequestModal({ id, canEdit, canApprove, onClose, onChanged, onEditPlan }) {
  const [d, setD] = useState(null)
  const [busy, setBusy] = useState('')
  const [remarks, setRemarks] = useState('')
  const [comment, setComment] = useState('')
  const [when, setWhen] = useState({ kind: 'PERMANENT', from: '', to: '' })
  const [mcOpen, setMcOpen] = useState(null)          // a big request: the MAJ_CAT whose plans are open on top
  const [stale, setStale] = useState(null)            // a big request: { TOTAL, BY_MAJ_CAT } once checked
  const load = () => contPlanAPI.request(id).then(r => {
    const x = r.data.data
    setD(x); setRemarks(x.REMARKS || '')
    setWhen({ kind: x.KIND || 'PERMANENT', from: x.VALID_FROM && x.VALID_FROM >= today() ? x.VALID_FROM : '', to: x.VALID_TO || '' })
  }).catch(e => { toast.error(e?.response?.data?.detail || 'Could not read the request'); onClose() })
  useEffect(() => { load() }, [id])                   // eslint-disable-line react-hooks/exhaustive-deps
  // a big request: the out-of-date check after it opens (one read of the plan table), again after every change
  useEffect(() => {
    if (!d?.PAGED || !['DRAFT', 'PARKED', 'RETURNED'].includes(d.STATUS)) { setStale(null); return }
    let live = true
    setStale(null)
    contPlanAPI.requestStale(d.REQ_ID).then(r => { if (live) setStale(r.data.data) })
      .catch(() => { if (live) setStale(null) })
    return () => { live = false }
  }, [d])
  useEffect(() => {
    // Esc closes the top window: a MAJ_CAT's plans first, then the request
    const onKey = (e) => { if (e.key === 'Escape') { e.stopPropagation(); if (mcOpen) setMcOpen(null); else onClose() } }
    window.addEventListener('keydown', onKey, true)
    return () => window.removeEventListener('keydown', onKey, true)
  }, [onClose, mcOpen])
  const act = async (what, fn, ok) => {
    setBusy(what)
    try {
      const r = await fn()
      toast.success(r.data.message || ok)
      setD(r.data.data)
      onChanged?.()
    } catch (e) {
      const det = e?.response?.data?.detail || 'Could not do that'
      toast.error(det, { duration: 7000 })
      if (e?.response?.status === 409) load()
    } finally {
      setBusy('')
    }
  }
  // cancel a dated change not started / end a running one; the request is read again
  const stopPeriod = async (p) => {
    setBusy(`p${p.ID}`)
    try {
      const r = await contPlanAPI.cancelPeriod(p.ID)
      toast.success(r.data.message)
      await load()
      onChanged?.()
    } catch (e) {
      toast.error(e?.response?.data?.detail || 'Could not do that', { duration: 7000 })
    } finally {
      setBusy('')
    }
  }
  if (!d) {
    return (
      <div className="fixed inset-0 z-[80] bg-black/30 flex items-center justify-center p-4">
        <div className="bg-white rounded-lg p-6 flex items-center gap-2 text-sm text-gray-500"><Loader2 size={16} className="animate-spin" /> Reading the request…</div>
      </div>
    )
  }
  const mine = d.MINE && canEdit
  const editable = mine && ['DRAFT', 'RETURNED'].includes(d.STATUS)
  const dated = when.kind === 'DATED'
  const whenOk = !dated || (when.from && when.from >= today() && (!when.to || when.to >= when.from))
  // out of date: a big request's count comes from the check (null while checking — the approval checks again anyway)
  const ood = d.PAGED ? (stale ? stale.TOTAL : null) : d.out_of_date
  const nPlans = d.PAGED ? d.PLAN_COUNT : d.plans.length
  return (
    <>
    <div className="fixed inset-0 z-[80] bg-black/30 flex items-center justify-center p-4" onClick={onClose}>
      <div className="bg-white rounded-lg shadow-2xl w-full max-w-5xl max-h-[92vh] flex flex-col" onClick={e => e.stopPropagation()}>
        <div className="flex flex-wrap items-center gap-2 px-4 py-3 border-b border-gray-100 text-xs">
          <span className="font-semibold text-gray-800 text-sm">REQ-{d.REQ_ID} · {d.GRID}</span>
          <StatusChip s={d.STATUS} />
          {d.KIND === 'DATED' && <span className="flex items-center gap-1 px-1.5 py-0.5 rounded bg-sky-50 text-sky-800"><CalendarClock size={11} /> {kindText(d)}</span>}
          {d.SOURCE === 'UPLOAD' && <span className="flex items-center gap-1 px-1.5 py-0.5 rounded bg-gray-100 text-gray-700" title="Made from an uploaded file"><FileSpreadsheet size={11} /> {d.FILE_NAME || 'upload'}</span>}
          {d.SOURCE === 'GET_DATA' && <span className="flex items-center gap-1 px-1.5 py-0.5 rounded bg-gray-100 text-gray-700" title="Made from a Get Data job's table (Snowflake)"><FileSpreadsheet size={11} /> {d.FILE_NAME || 'Get Data job'}</span>}
          {d.SOURCE === 'SNOWFLAKE' && <span className="flex items-center gap-1 px-1.5 py-0.5 rounded bg-sky-50 text-sky-800" title="Made from a grid's monthly plan, loaded from Snowflake by its Get Data job (CONT% Plan › Monthly plans)"><FileSpreadsheet size={11} /> {d.FILE_NAME || 'Monthly plan (Get Data)'}</span>}
          <span className="text-gray-500">by {d.CREATED_NAME || d.CREATED_BY} · {d.PLANS} plan{d.PLANS === 1 ? '' : 's'} · {d.STORES} store{d.STORES === 1 ? '' : 's'}{d.HAS_CO ? ' + CO' : ''} · {d.MAJ_CATS} MAJ_CAT · biggest move {d.MAX_MOVE} pts</span>
          {d.DECIDED && d.STATUS !== 'PARKED' && (
            <span className={`px-1.5 py-0.5 rounded font-semibold ${['RETURN', 'REJECT'].includes(d.DECIDED.ACTION) ? 'bg-amber-50 text-amber-800' : 'bg-emerald-50 text-emerald-800'}`}
              title={d.DECIDED.COMMENT || ''}>{d.DECIDED.TEXT} · {d.DECIDED.AT}</span>
          )}
          <div className="flex-1" />
          <button onClick={onClose} title="Close (Esc)"><X size={15} className="text-gray-400" /></button>
        </div>
        <div className="px-4 py-3 overflow-auto space-y-3 text-xs">
          <div className="flex flex-wrap items-center gap-2"><span className="text-gray-500">Approval:</span> <Levels r={d} /></div>
          {d.PAGED && ood == null && ['DRAFT', 'PARKED', 'RETURNED'].includes(d.STATUS) && (
            <div className="flex items-center gap-1.5 text-gray-500"><Loader2 size={12} className="animate-spin" /> Checking whether plans changed in the table since this request was made…</div>
          )}
          {ood > 0 && (
            <div className="rounded border border-rose-200 bg-rose-50 text-rose-800 px-3 py-2">
              <b>{ood.toLocaleString('en-IN')} plan{ood === 1 ? '' : 's'} changed in the table</b> since this request was made (another request was applied). It cannot be applied as it is:
              {d.STATUS === 'PARKED' ? ' the approver returns it, then the maker updates it to the live plan.' : ' update it to the live plan, check the values, and submit again.'}
            </div>
          )}
          {d.STATUS === 'PARKED' && d.NEXT_LEVEL && (
            <div className="rounded border border-violet-200 bg-violet-50/50 px-3 py-1.5 text-violet-900">
              {d.NEXT_LEVEL.POOL ? (
                <>Waiting for <b>one approval</b> from: {Object.entries((d.NEXT_LEVEL.APPROVERS || []).reduce((m, a) => ({ ...m, [a.LEVEL]: [...(m[a.LEVEL] || []), a.LABEL] }), {}))
                  .map(([lv, who]) => `${who.join(', ')} (level ${lv})`).join('; ')} — or an admin
                  {(d.NEXT_LEVEL.WHY || []).length > 1 && <span className="text-gray-500"> ({d.NEXT_LEVEL.WHY.slice(1).join('; ')})</span>}</>
              ) : d.NEXT_LEVEL.ALL ? (
                // All approve: an approval from every level, any order
                <>Waiting for <b>an approval from every level</b> — or an admin:
                  <span className="inline-flex flex-wrap gap-1 ml-1 align-middle">
                    {(d.WAITING_LEVELS || []).map(x => (
                      <span key={x.LEVEL} className={`px-1.5 rounded text-[11px] ${x.DONE ? 'bg-emerald-100 text-emerald-800' : 'bg-amber-100 text-amber-800'}`}>
                        L{x.LEVEL} {x.NAME}: {(d.NEXT_LEVEL.APPROVERS || []).filter(a => a.LEVEL === x.LEVEL).map(a => a.LABEL).join(', ')}{x.DONE ? ' ✓' : ' · waiting'}
                      </span>
                    ))}
                  </span></>
              ) : (
                <>Waiting for <b>level {d.NEXT_LEVEL.LEVEL} ({d.NEXT_LEVEL.NAME})</b>{d.NEXT_LEVEL.STEPS ? ` — step ${d.NEXT_LEVEL.STEP} of ${d.NEXT_LEVEL.STEPS}` : ''}
                  {!d.PARTS && (d.NEXT_LEVEL.APPROVERS || []).length > 0 && <>: {d.NEXT_LEVEL.APPROVERS.map(a => a.LABEL).join(', ')}</>}</>
              )}
              {(d.LEVELS || []).some(l => l.SKIPPED) && <span className="text-gray-500"> — {d.LEVELS.filter(l => l.SKIPPED).map(l => `L${l.LEVEL}`).join(', ')} skipped: the maker approves that level</span>}
              {d.PARTS && (
                // the level is split by data scope: each approver approves the plans in their scope
                <div className="mt-1 space-y-0.5">
                  <div className="text-gray-600">Split by data scope — each approver approves their part; {d.PLANS_LEFT} plan(s) still to approve:</div>
                  {d.PARTS.map(x => (
                    <div key={x.LABEL} className="flex flex-wrap items-center gap-2">
                      <span className={`px-1.5 rounded text-[11px] font-semibold ${x.DONE ? 'bg-emerald-100 text-emerald-800' : 'bg-amber-100 text-amber-800'}`}>{x.DONE ? 'approved' : 'waiting'}</span>
                      <b>{x.LABEL}</b><span className="text-gray-600">{x.PART}</span>
                    </div>
                  ))}
                </div>
              )}
            </div>
          )}
          {d.STATUS === 'PARKED' && d.CAN_DECIDE && d.MY_PART && (
            <div className="rounded border border-emerald-200 bg-emerald-50 text-emerald-900 px-3 py-1.5">Your approval covers your part: <b>{d.MY_PART}</b></div>
          )}
          {d.plans_hidden > 0 && (
            <div className="text-gray-500">{d.plans_hidden} plan(s) of this request are outside your data scope and not shown — other approvers approve them.</div>
          )}
          {d.STATUS === 'PARKED' && !d.CAN_DECIDE && d.WHY_NOT && !d.MINE && (
            <div className="rounded border border-amber-200 bg-amber-50 text-amber-900 px-3 py-1.5">{d.WHY_NOT}</div>
          )}
          {d.PAGED ? (
            <MajCatSummary d={d} stale={stale} onOpen={setMcOpen} />
          ) : (
            <PlanCards req={d} plans={d.plans} editable={editable} busy={busy} onEditPlan={onEditPlan}
              onRemove={p => act(`rm${p.ST_CD}|${p.MAJ_CAT}`, () => contPlanAPI.removePlan(d.REQ_ID, p.ST_CD, p.MAJ_CAT), 'Taken out')}
              empty="No plans in this request yet — add plans from the Plans tab." />
          )}

          {editable && (
            <div className="rounded border border-gray-200 p-2 space-y-2">
              <label className="block text-[11px] text-gray-600">Remarks (required) — why the plan changes
                <textarea value={remarks} onChange={e => setRemarks(e.target.value)} rows={2} className="mt-1 w-full border border-gray-300 rounded px-2 py-1 text-xs" />
              </label>
              <div className="flex flex-wrap items-center gap-3 text-[11px] text-gray-700">
                <span className="text-gray-500">When approved:</span>
                <label className="flex items-center gap-1"><input type="radio" checked={!dated} onChange={() => setWhen(w => ({ ...w, kind: 'PERMANENT' }))} /> Change for good</label>
                <label className="flex items-center gap-1"><input type="radio" checked={dated} onChange={() => setWhen(w => ({ ...w, kind: 'DATED', from: w.from || today() }))} /> For a period</label>
                {dated && (
                  <>
                    <label className="flex items-center gap-1">From <input type="date" min={today()} value={when.from} onChange={e => setWhen(w => ({ ...w, from: e.target.value }))} className="border border-gray-300 rounded px-1 py-0.5" /></label>
                    <label className="flex items-center gap-1">To <input type="date" min={when.from || today()} value={when.to} onChange={e => setWhen(w => ({ ...w, to: e.target.value }))} className="border border-gray-300 rounded px-1 py-0.5" /></label>
                    {when.to && <button type="button" onClick={() => setWhen(w => ({ ...w, to: '' }))} className="text-gray-500 hover:underline">no end</button>}
                  </>
                )}
              </div>
              {dated && (
                <div className={`text-[11px] ${whenOk ? 'text-gray-500' : 'text-rose-700'}`}>
                  {!whenOk ? 'From is today or later, and To is on or after From.'
                    : `The new plans hold from ${when.from}${when.to ? ` to ${when.to}; the day after, the plans they replace come back (a plan changed in between is left as it is)` : ' with no end — they stay'}. A From of today starts at the approval.`}
                </div>
              )}
              <div className="flex flex-wrap gap-1.5">
                <button disabled={!!busy || !nPlans || !remarks.trim() || !whenOk}
                  onClick={() => act('submit', () => contPlanAPI.submit(d.REQ_ID, remarks, when.kind, dated ? when.from : null, dated && when.to ? when.to : null), 'Parked')}
                  className="flex items-center gap-1 px-3 py-1.5 rounded bg-indigo-600 text-white font-semibold hover:bg-indigo-700 disabled:opacity-40">
                  {busy === 'submit' ? <Loader2 size={12} className="animate-spin" /> : <Send size={12} />} Submit for approval
                </button>
                {ood > 0 && (
                  <button disabled={!!busy} onClick={() => act('rebase', () => contPlanAPI.rebase(d.REQ_ID), 'Updated')}
                    className="flex items-center gap-1 px-3 py-1.5 rounded border border-gray-300 hover:bg-gray-50"><RefreshCw size={12} /> Update to live plan</button>
                )}
                <button disabled={!!busy} onClick={() => act('withdraw', () => contPlanAPI.withdraw(d.REQ_ID), 'Withdrawn')}
                  className="flex items-center gap-1 px-3 py-1.5 rounded border border-gray-300 text-rose-700 hover:bg-rose-50"><Ban size={12} /> Withdraw</button>
              </div>
            </div>
          )}
          {mine && d.STATUS === 'PARKED' && (
            <button disabled={!!busy} onClick={() => act('withdraw', () => contPlanAPI.withdraw(d.REQ_ID), 'Withdrawn')}
              className="flex items-center gap-1 px-3 py-1.5 rounded border border-gray-300 text-rose-700 hover:bg-rose-50"><Ban size={12} /> Withdraw</button>
          )}
          {d.CAN_DECIDE && canApprove && (
            <div className="rounded border border-violet-200 bg-violet-50/50 p-2 space-y-2">
              <div className="text-[11px] text-gray-700"><b>Your decision{d.NEXT_LEVEL?.POOL || d.NEXT_LEVEL?.ALL ? '' : ` — level ${d.NEXT_LEVEL?.LEVEL} (${d.NEXT_LEVEL?.NAME})`}</b>. {d.NEXT_LEVEL?.ALL ? 'Every level approves, in any order; the last approval writes the plans (an admin\'s writes them at once).'
                : d.LEVEL_DONE + 1 !== (d.LEVELS || []).length ? 'The next level approves after you.'
                : d.KIND === 'DATED' ? `This is the last level: approving schedules the dated change (${kindText(d)}); a From of today writes the plans now.`
                  : 'This is the last level: approving writes the plans to the table now.'}</div>
              <textarea value={comment} onChange={e => setComment(e.target.value)} rows={2} placeholder="Comment (required to return or reject)"
                className="w-full border border-gray-300 rounded px-2 py-1 text-xs" />
              <div className="flex flex-wrap gap-1.5">
                <button disabled={!!busy || ood > 0} title={ood > 0 ? 'Out of date — return it to the maker' : ''}
                  onClick={() => act('approve', () => contPlanAPI.decide(d.REQ_ID, 'APPROVE', comment), 'Approved')}
                  className="flex items-center gap-1 px-3 py-1.5 rounded bg-emerald-600 text-white font-semibold hover:bg-emerald-700 disabled:opacity-40">
                  {busy === 'approve' ? <Loader2 size={12} className="animate-spin" /> : <Check size={12} />} {d.NEXT_LEVEL?.POOL || d.NEXT_LEVEL?.ALL ? 'Approve' : `Approve level ${d.NEXT_LEVEL?.LEVEL}`}
                </button>
                <button disabled={!!busy || !comment.trim()} onClick={() => act('return', () => contPlanAPI.decide(d.REQ_ID, 'RETURN', comment), 'Returned')}
                  className="flex items-center gap-1 px-3 py-1.5 rounded border border-gray-300 hover:bg-gray-50 disabled:opacity-40"><Undo2 size={12} /> Return to maker</button>
                <button disabled={!!busy || !comment.trim()} onClick={() => act('reject', () => contPlanAPI.decide(d.REQ_ID, 'REJECT', comment), 'Rejected')}
                  className="flex items-center gap-1 px-3 py-1.5 rounded border border-gray-300 text-rose-700 hover:bg-rose-50 disabled:opacity-40"><Ban size={12} /> Reject</button>
              </div>
            </div>
          )}
          {d.periods?.length > 0 && (
            <div>
              <div className="flex items-center gap-1 text-[10px] font-semibold text-gray-500 uppercase tracking-wide mb-1"><CalendarClock size={11} /> Dated changes</div>
              <div className="overflow-x-auto rounded border border-gray-200">
                <table className="text-[11.5px] min-w-full">
                  <thead><tr className="text-gray-500 bg-gray-50">
                    {['PLAN', 'FROM', 'TO', 'STATUS', 'STARTED', 'ENDED', 'NOTE', ''].map(h => <th key={h} className="text-left px-2 py-1 font-semibold">{h}</th>)}
                  </tr></thead>
                  <tbody>
                    {d.periods.map(p => {
                      const cancel = p.STATUS === 'PENDING' && (mine || canApprove)
                      const end = p.STATUS === 'ACTIVE' && canApprove
                      return (
                        <tr key={p.ID} className="border-t border-gray-100">
                          <td className="px-2 py-0.5 font-semibold">{p.ST_CD === 'CO' ? 'CO (national)' : p.ST_CD} · {p.MAJ_CAT}</td>
                          <td className="px-2 py-0.5 font-mono">{p.VALID_FROM}</td>
                          <td className="px-2 py-0.5 font-mono">{p.VALID_TO || 'no end'}</td>
                          <td className="px-2 py-0.5"><PeriodChip s={p.STATUS} /></td>
                          <td className="px-2 py-0.5 font-mono text-gray-500">{p.STARTED_AT || ''}</td>
                          <td className="px-2 py-0.5 font-mono text-gray-500">{p.ENDED_AT || ''}</td>
                          <td className="px-2 py-0.5 text-gray-500">{p.NOTE || ''}</td>
                          <td className="px-2 py-0.5 text-right whitespace-nowrap">
                            {(cancel || end) && (
                              <button disabled={!!busy} onClick={() => stopPeriod(p)}
                                title={end ? 'End it now: the plan it replaced comes back (if the plan still holds this change)' : 'Cancel it: it never starts'}
                                className="inline-flex items-center gap-1 text-rose-700 hover:underline disabled:opacity-40">
                                {busy === `p${p.ID}` ? <Loader2 size={11} className="animate-spin" /> : end ? <StopCircle size={11} /> : <Ban size={11} />} {end ? 'End now' : 'Cancel'}
                              </button>
                            )}
                          </td>
                        </tr>
                      )
                    })}
                  </tbody>
                </table>
              </div>
            </div>
          )}
          {d.emails?.length > 0 && (
            <div>
              <div className="flex items-center gap-1 text-[10px] font-semibold text-gray-500 uppercase tracking-wide mb-1"><Mail size={11} /> E-mails</div>
              <div className="space-y-1">
                {d.emails.map((m, i) => (
                  <div key={i} className="flex flex-wrap gap-x-2 text-gray-700">
                    <span className="font-mono text-[10.5px] text-gray-400">{m.AT}</span>
                    <b>{m.EVENT}</b>
                    <span className={`font-semibold ${MAIL_TONE[m.STATUS] || ''}`}>{m.STATUS === 'NOT_SENT' ? 'not sent' : m.STATUS.toLowerCase()}</span>
                    {m.TO_LIST && <span>to {m.TO_LIST}</span>}
                    {m.CC_LIST && <span className="text-gray-500">cc {m.CC_LIST}</span>}
                    {m.ERROR && <span className="text-gray-500">— {m.ERROR}</span>}
                  </div>
                ))}
              </div>
            </div>
          )}
          {d.log.length > 0 && (
            <div>
              <div className="text-[10px] font-semibold text-gray-500 uppercase tracking-wide mb-1">Log</div>
              <div className="border-l-2 border-gray-200 ml-1.5 space-y-1.5">
                {d.log.map((x, i) => (
                  <div key={i} className="pl-3 text-gray-700">
                    <span className="font-mono text-[10.5px] text-gray-400">{x.AT}</span> · <b>{x.ACTION}</b>{x.LEVEL ? ` level ${x.LEVEL}` : ''} · {x.BY_NAME || x.BY_USER}
                    {x.BY_MOBILE && <span className="font-mono text-gray-500"> ({x.BY_MOBILE})</span>}
                    {x.COMMENT && <span className="text-gray-500"> — {x.COMMENT}</span>}
                  </div>
                ))}
              </div>
            </div>
          )}
        </div>
      </div>
    </div>
    {mcOpen && (
      <MajCatPlans req={d} mc={mcOpen} editable={editable} onEditPlan={onEditPlan} onBack={() => setMcOpen(null)}
        onChanged={nd => { setD(nd); onChanged?.() }} />
    )}
    </>
  )
}
