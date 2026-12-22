import { Fragment, useEffect, useRef, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { Boxes, LayoutDashboard, Layers, Cpu, ClipboardCheck, Check, Loader2, RefreshCw, AlertTriangle, XCircle, Info,
  CheckCircle2, ShieldCheck } from 'lucide-react'
import { C } from '@/theme/colors'
import { Tip, InfoTip } from '@/components/sz1/Sz1Ui'
import ScopeNote from '@/components/rls/ScopeNote'

// The BIN2BIN ALC kit. Tables, panels, tiles, KPIs and modals come from the
// 1SZ ALC kit (components/sz1/Sz1Ui); this file adds the module header, the
// check list, status badges, the job-poll hook and the words the pages share.
// Spec: docs/BIN2BIN_ALC_BLUEPRINT.md.

export const RULE_WORDS = { SAME: 'Own RDC only', HOME_FIRST: 'Own RDC first', ANY: 'All RDCs' }
export const RULE_HELP = {
  SAME: 'A bin goes only to stores of its own warehouse. Nothing crosses RDCs.',
  HOME_FIRST: 'Stores of the bin’s own warehouse are tried first; another RDC’s stores only when none of them fits.',
  ANY: 'Every listed store competes for every bin, whatever its warehouse.',
}
export const STRATEGY_WORDS = { ONE_BIN_ALL_STORES: 'One bin → best store', ONE_STORE_ALL_BINS: 'One store → best bins' }
export const LEVEL_WORDS = { MAJ_CAT: 'MAJ_CAT', SIZE: 'MAJ_CAT × size', MAJ_CAT_SIZE: 'Size, then MAJ_CAT' }
export const REASON_WORDS = {
  NO_DEMAND_KEY: { name: 'No store asks for it', help: 'None of the listed stores needs any category the bin holds — out of season, or not merchandise.' },
  NO_STORE_FOR_RDC: { name: 'No store for its RDC', help: 'The warehouse rule leaves no store that wants the bin. Widen the rule or add stores of that RDC.' },
  REQ_TAKEN: { name: 'Requirement taken', help: 'At the start a store could take it, but bins aligned earlier used that store’s requirement. Try “Biggest bins first” or the other strategy.' },
  BELOW_THRESHOLD: { name: 'Below threshold', help: 'Even at the start no store needed enough of this bin — usually a very mixed bin.' },
  STORE_CAPS: { name: 'Store caps', help: 'Stores that fit were already at their bin or excess cap.' },
  SMALL_BIN: { name: 'Small bin', help: 'Below the smallest bin size.' },
  STOPPED: { name: 'Run stopped', help: 'The run was stopped before this bin’s turn.' },
}
export const STATUS_TONE = { DONE: 'green', PARKED: 'indigo', APPROVED: 'green', RUNNING: 'blue', PAUSED: 'amber', STOPPED: 'amber',
                             FAILED: 'red', CANCELLED: 'slate', DISCARDED: 'slate', ACTIVE: 'indigo', DISPATCHED: 'green',
                             RELEASED: 'slate' }
const TONES = { indigo: [C.primary, C.primaryLt], green: [C.green, C.greenBg], amber: [C.amber, C.amberBg], red: [C.red, C.redBg],
                blue: [C.blue, C.blueBg], slate: [C.textSub, '#f1f5f9'] }
const GRAD = 'linear-gradient(120deg, #0f172a 0%, #1e3a8a 45%, #4f46e5 100%)'

export const STEPS = [
  { key: 'overview', name: 'Overview', path: '/bin2bin', icon: LayoutDashboard, tip: 'Where the cycle stands and what needs attention.' },
  { key: 'prepare', name: 'Prepare', path: '/bin2bin/prepare', icon: Layers, tip: 'Generate the store list, the bin inventory and the requirement; check and freeze them into a pack.' },
  { key: 'run', name: 'Run', path: '/bin2bin/run', icon: Cpu, tip: 'Choose how bins find stores, sweep the thresholds, run a session.' },
  { key: 'sessions', name: 'Sessions', path: '/bin2bin/sessions', icon: ClipboardCheck, tip: 'Every run: bins sent, bins left and why, stores, categories, exports.' },
  { key: 'approve', name: 'Approve', path: '/bin2bin/approve', icon: ShieldCheck, tip: 'Re-check a parked session against live stock, post it to Pend ALC, lock its bins, hand the warehouse its transfer list.' },
]
export const CHANGE_WORDS = {
  EMPTY: 'bin empty now', IN_MOTION: 'putaway / pick open', QTY: 'total changed', CONTENT: 'articles changed',
}

export function StatusBadge({ s, x }) {
  const [fg, bg] = TONES[STATUS_TONE[s]] || TONES.slate
  return (
    <span style={{ display: 'inline-flex', alignItems: 'center', gap: 4, fontSize: 11, fontWeight: 700, color: fg, background: bg,
                   borderRadius: 999, padding: '3px 10px', whiteSpace: 'nowrap' }}>
      {(s === 'RUNNING') && <Loader2 size={11} className="animate-spin" />}{s}{x ? ` · ${x}` : ''}
    </span>
  )
}

/**
 * The header of every BIN2BIN ALC page: module + title, the flow rail, refresh.
 * state — { prepare: 'done'|'warn'|'todo'|'running', run: …, sessions: … } colours the rail.
 * tabs  — [{ key, label, badge: { text, tone } }] with tab + onTab, shown on a second row.
 */
export function BbaHeader({ current, title, subtitle, state = {}, extra, onRefresh, tabs, tab, onTab, scoped = false }) {
  const nav = useNavigate()
  return (
    <section style={{ background: C.card, border: `1px solid ${C.cardBorder}`, borderRadius: 14, overflow: 'hidden',
                      boxShadow: '0 1px 3px rgba(15,23,42,.06)' }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 12, flexWrap: 'wrap', padding: '8px 12px',
                    background: 'linear-gradient(90deg, #eef2ff 0%, #f0f9ff 30%, #ffffff 62%)' }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 10, minWidth: 0 }}>
          <span style={{ width: 34, height: 34, borderRadius: 10, background: GRAD, color: '#fff', display: 'grid', placeItems: 'center',
                         flex: '0 0 34px', boxShadow: '0 4px 12px rgba(30,58,138,.28)' }}><Boxes size={17} /></span>
          <div style={{ minWidth: 0 }}>
            <div style={{ fontSize: 10, fontWeight: 800, letterSpacing: '.1em', textTransform: 'uppercase', color: C.primary, lineHeight: 1.2 }}>BIN2BIN ALC</div>
            <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
              <h1 style={{ fontSize: 16, fontWeight: 800, color: C.text, margin: 0, whiteSpace: 'nowrap', lineHeight: 1.3 }}>{title}</h1>
              {subtitle && <InfoTip tip={{ title, body: subtitle }} />}
              {scoped && <ScopeNote />}
            </div>
          </div>
        </div>
        <nav aria-label="BIN2BIN ALC flow" style={{ flex: '1 1 380px', display: 'flex', alignItems: 'center', minWidth: 0, overflowX: 'auto' }}>
          {STEPS.map((s, i) => {
            const now = s.key === current
            const st = state[s.key]
            const col = now ? C.primary : st === 'done' ? C.green : st === 'running' ? C.indigo : st === 'warn' ? C.amber : '#cbd5e1'
            const filled = now || ['done', 'running', 'warn'].includes(st)
            const SIcon = s.icon
            return (
              <Fragment key={s.key}>
                <Tip tip={{ title: s.name, body: s.tip }}>
                  <button type="button" onClick={() => nav(s.path)} aria-current={now ? 'page' : undefined}
                    style={{ display: 'flex', alignItems: 'center', gap: 6, padding: '4px 10px 4px 4px', borderRadius: 999, cursor: 'pointer',
                             border: `1px solid ${now ? C.primary : 'transparent'}`, background: now ? '#fff' : 'transparent', whiteSpace: 'nowrap' }}>
                    <span style={{ width: 20, height: 20, borderRadius: '50%', display: 'grid', placeItems: 'center', border: `1.5px solid ${col}`,
                                   background: filled ? col : '#fff', color: filled ? '#fff' : C.textSub }}>
                      {st === 'running' && !now ? <Loader2 size={11} className="animate-spin" />
                        : st === 'done' && !now ? <Check size={11} strokeWidth={3} /> : <SIcon size={11} />}
                    </span>
                    <span style={{ fontSize: 12, fontWeight: now ? 800 : 600, color: now ? C.primary : C.text }}>{s.name}</span>
                  </button>
                </Tip>
                {i < STEPS.length - 1 && <span style={{ flex: '1 1 10px', minWidth: 8, maxWidth: 44, height: 2, margin: '0 2px',
                                                         background: st === 'done' ? C.greenBd : '#e2e8f0' }} />}
              </Fragment>
            )
          })}
        </nav>
        <div style={{ display: 'flex', alignItems: 'center', gap: 6, marginLeft: 'auto' }}>
          {extra}
          {onRefresh && (
            <Tip tip="Reload">
              <button type="button" onClick={onRefresh} aria-label="Refresh"
                style={{ width: 30, height: 30, borderRadius: 9, border: `1px solid ${C.cardBorder}`, background: '#fff', cursor: 'pointer',
                         display: 'grid', placeItems: 'center', color: C.textSub }}><RefreshCw size={14} /></button>
            </Tip>
          )}
        </div>
      </div>
      {tabs?.length > 0 && (
        <div role="tablist" style={{ display: 'flex', gap: 2, padding: '0 6px', borderTop: `1px solid ${C.cardBorder}`, overflowX: 'auto' }}>
          {tabs.map(t => {
            const on = t.key === tab
            const [bfg, bbg] = TONES[t.badge?.tone] || TONES.slate
            return (
              <button key={t.key} type="button" role="tab" aria-selected={on} onClick={() => onTab?.(t.key)}
                style={{ display: 'flex', alignItems: 'center', gap: 7, padding: '0 12px', minHeight: 38, cursor: 'pointer', border: 'none',
                         background: 'none', whiteSpace: 'nowrap', fontSize: 12.5, fontWeight: on ? 800 : 600,
                         color: on ? C.primary : C.textSub, boxShadow: on ? `inset 0 -2.5px 0 ${C.primary}` : 'none' }}>
                {t.label}
                {t.badge && <span style={{ fontSize: 10.5, fontWeight: 700, color: bfg, background: bbg, borderRadius: 999, padding: '1px 7px' }}>{t.badge.text}</span>}
              </button>
            )
          })}
        </div>
      )}
    </section>
  )
}

const LEVEL = {
  block: { icon: XCircle, fg: C.red, bg: C.redBg, bd: C.redBd, word: 'Must fix' },
  warn: { icon: AlertTriangle, fg: C.amber, bg: C.amberBg, bd: C.amberBd, word: 'Warning' },
  note: { icon: Info, fg: C.blue, bg: C.blueBg, bd: C.blueBd, word: 'Note' },
  info: { icon: Info, fg: C.textSub, bg: '#f8fafc', bd: C.cardBorder, word: 'Info' },
}

/** Input checks: [{ code, level: block|warn|note, title, count, examples, fix }]. */
export function CheckList({ items = [], empty = 'Every check passed' }) {
  if (!items.length) {
    return <div style={{ display: 'flex', alignItems: 'center', gap: 8, fontSize: 12.5, color: C.green, fontWeight: 600 }}>
      <CheckCircle2 size={16} /> {empty}</div>
  }
  const order = { block: 0, warn: 1, note: 2, info: 3 }
  return (
    <div style={{ display: 'grid', gap: 6 }}>
      {[...items].sort((a, b) => (order[a.level] ?? 9) - (order[b.level] ?? 9)).map((c, i) => {
        const L = LEVEL[c.level] || LEVEL.info
        const Icon = L.icon
        return (
          <div key={`${c.code}-${i}`} style={{ border: `1px solid ${L.bd}`, background: L.bg, borderRadius: 10, padding: '8px 11px' }}>
            <div style={{ display: 'flex', alignItems: 'center', gap: 8, fontSize: 12.5 }}>
              <Icon size={15} color={L.fg} style={{ flex: '0 0 15px' }} />
              <span style={{ fontSize: 10.5, fontWeight: 800, color: L.fg, textTransform: 'uppercase', letterSpacing: '.04em' }}>{L.word}</span>
              <span style={{ fontFamily: 'ui-monospace, Consolas, monospace', fontSize: 11, color: C.textSub }}>{c.code}</span>
              <span style={{ color: C.text, fontWeight: 600 }}>{c.title}</span>
              {c.count ? <span style={{ marginLeft: 'auto', fontWeight: 800, color: L.fg, fontVariantNumeric: 'tabular-nums' }}>{Number(c.count).toLocaleString()}</span> : null}
            </div>
            {(c.examples?.length > 0 || c.fix) && (
              <div style={{ marginTop: 4, marginLeft: 23, fontSize: 11.5, color: C.textSub, lineHeight: 1.5 }}>
                {c.examples?.length > 0 && <div>{c.examples.slice(0, 12).map(x => (typeof x === 'object' ? JSON.stringify(x) : String(x))).join(' · ')}</div>}
                {c.fix && <div style={{ color: C.text }}>→ {c.fix}</div>}
              </div>
            )}
          </div>
        )
      })}
    </div>
  )
}

export function Progress({ pct = 0, text, tone = 'indigo' }) {
  const [fg] = TONES[tone] || TONES.indigo
  return (
    <div>
      <div style={{ height: 10, background: '#f1f5f9', borderRadius: 6, overflow: 'hidden' }}>
        <div style={{ height: '100%', width: `${Math.max(0, Math.min(100, pct || 0))}%`, background: `linear-gradient(90deg, ${fg}, #6366f1)`,
                      transition: 'width .3s' }} />
      </div>
      {text && <div style={{ fontSize: 12, color: C.textSub, marginTop: 5 }}>{text}</div>}
    </div>
  )
}

/** Poll fetch(id) every 1.5 s while the job runs; calls onDone(row) once it stops. */
export function useJobPoll(fetch, id, onDone, isRunning = r => ['RUNNING', 'PAUSED'].includes(r?.STATUS)) {
  const [row, setRow] = useState(null)
  const done = useRef(onDone)
  done.current = onDone
  useEffect(() => {
    if (!id) { setRow(null); return undefined }
    let alive = true
    let timer = null
    const tick = async () => {
      try {
        const { data: r } = await fetch(id)
        if (!alive) return
        setRow(r.data)
        if (isRunning(r.data)) timer = setTimeout(tick, 1500)
        else done.current?.(r.data)
      } catch {
        if (alive) timer = setTimeout(tick, 3000)
      }
    }
    tick()
    return () => { alive = false; clearTimeout(timer) }
  }, [id])            // eslint-disable-line react-hooks/exhaustive-deps
  return row
}

/** Remember a page's form between visits (per browser). Storage may be blocked: then it simply does not remember. */
export function useStored(key, initial) {
  const [v, setV] = useState(() => {
    try { const s = window.localStorage.getItem(key); return s ? { ...initial, ...JSON.parse(s) } : initial } catch { return initial }
  })
  useEffect(() => { try { window.localStorage.setItem(key, JSON.stringify(v)) } catch { /* storage blocked */ } }, [key, v])
  return [v, setV]
}

/** Toggle chips for a multi-select. */
export function ChipPicker({ options = [], value = [], onChange, empty = 'all' }) {
  const set = new Set(value)
  return (
    <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6, alignItems: 'center' }}>
      {options.map(o => {
        const on = set.has(o)
        return (
          <button key={o} type="button" onClick={() => onChange(on ? value.filter(x => x !== o) : [...value, o])}
            style={{ fontSize: 11.5, fontWeight: on ? 700 : 500, borderRadius: 999, padding: '3px 10px', cursor: 'pointer',
                     border: `1px solid ${on ? C.primary : C.cardBorder}`, background: on ? C.primaryLt : '#fff', color: on ? C.primary : C.textSub }}>
            {o}
          </button>
        )
      })}
      {!value.length && <span style={{ fontSize: 11.5, color: C.textMuted }}>({empty})</span>}
    </div>
  )
}

export function Field({ label, tip, children, width }) {
  return (
    <label style={{ display: 'block', minWidth: 0, width }}>
      <span style={{ display: 'flex', alignItems: 'center', gap: 5, fontSize: 11.5, fontWeight: 700, color: C.textSub, margin: '0 0 4px' }}>
        {label}{tip && <InfoTip tip={tip} size={12} />}
      </span>
      {children}
    </label>
  )
}

export const inputStyle = { width: '100%', border: `1px solid ${C.inputBd}`, borderRadius: 8, padding: '6px 9px', fontSize: 12.5,
                            background: '#fff', color: C.text, minWidth: 0 }

export function Toggle({ on, onChange, label, tip }) {
  return (
    <Tip tip={tip}>
      <button type="button" onClick={() => onChange(!on)} aria-pressed={on}
        style={{ display: 'inline-flex', alignItems: 'center', gap: 8, border: 'none', background: 'none', cursor: 'pointer', padding: 0,
                 fontSize: 12.5, color: C.text, textAlign: 'left' }}>
        <span style={{ width: 34, height: 19, borderRadius: 999, background: on ? C.green : '#cbd5e1', position: 'relative', flex: '0 0 34px',
                       transition: 'background .15s' }}>
          <span style={{ position: 'absolute', top: 2, left: on ? 17 : 2, width: 15, height: 15, borderRadius: '50%', background: '#fff',
                         transition: 'left .15s' }} />
        </span>
        {label}
      </button>
    </Tip>
  )
}

/** Threshold passes, exactly as the engine builds them (bba_engine.thresholds). */
export function passList(pattern, start, min, step) {
  const s = +start, lo = +min, st = Math.max(+step || 1, 1e-6)
  if (pattern !== 'CASCADING') return [s]
  if (lo > s) return []
  const out = []
  for (let t = s; t > lo + 1e-9; t -= st) out.push(Math.round(t * 1e4) / 1e4)
  out.push(lo)
  return out
}

export const fmtPct = v => (v == null || v === '' ? '—' : `${(+v).toLocaleString(undefined, { maximumFractionDigits: 1 })}%`)
