/**
 * PendAlcTrendPage — Pending Allocation › Pending Trend (user, 2026-11-19).
 *
 * How pending moved between two dates, by MAJ_CAT, option (GEN_ART + CLR) or VAR_ART over all
 * stores. A key opens it store-wise (store × that key); a store-wise key goes one level finer
 * (option → VAR_ART → the ledger rows). Per row: pending at the start of From, + allocated,
 * − DO, − adhoc closed / cut, = pending at the end of To, with its age, and one trend column
 * per day / week / month. The "Rows pending" count opens the ledger rows behind it, each with
 * its whole life (approved, DO, adhoc close, pending at the end of To) — every pending is
 * trackable.
 *
 * Filters pick from the range's own distinct values with a search (GET /pend-alc/trend/values,
 * cascading on the other filters). The chart switches to a table, draws the measures picked and
 * can be hidden. Every figure also splits by how it was allocated (way: AUTO RL / TBC / TBL,
 * MANUAL, MANUAL GRT, 1SZ — user 2026-11-20): an Alloc way filter and a hover card on every trend
 * cell (the TOTAL row's too), on + Allocated and in the chart tooltip. The table holds EVERY row
 * of the view (user 2026-11-20: "NEED COMPLETE DATA"; sent column-wise, ~2 lakh at VAR_ART), so
 * its own filters, sort and CSV cover all of them. The rows window filters, searches and sorts
 * every row on the server (GhTable server mode), not only the 5,000 it shows.
 *
 * Rebuilt from ARS_PEND_ALC's own dates (backend app/services/pend_alc_trend.py): nothing
 * new is stored and nothing is written. 15–35 s on the live ledger → background calls.
 */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { RefreshCw, TrendingUp, X, Play, ChevronDown, BarChart3, Table2, Search, EyeOff, Eye } from 'lucide-react'
import {
  ResponsiveContainer, ComposedChart, Bar, Line, XAxis, YAxis, CartesianGrid, Tooltip,
} from 'recharts'
import { pendAlcAPI } from '@/services/api'
import useAuthStore from '@/store/authStore'
import { GhTable, Fig, fk, fmt } from '@/components/reports/GhTable'
import { FloatCard, HoverTable } from '@/components/reports/HoverTable'
import { filterActive } from '@/components/facons/ColumnFilter'
import { fmtDate, fmtDateTime, todayIst } from '@/utils/istTime'

const PAGE = 'PAGE_PEND_TREND'
const PREFS = 'pendTrend.table.'
const CHART_PREFS = 'pendTrend.chart.'

// the page's levels (all stores); a key opens it store-wise (ST_*)
const LEVELS = [
  { v: 'MAJ_CAT', label: 'MAJ_CAT' },
  { v: 'OPT', label: 'Option (GEN_ART + CLR)' },
  { v: 'VAR_ART', label: 'VAR_ART' },
]
const LEVEL_LABEL = {
  MAJ_CAT: 'MAJ_CAT', OPT: 'Option (GEN_ART + CLR)', VAR_ART: 'VAR_ART',
  ST_MAJ_CAT: 'Store-wise MAJ_CAT', ST_OPT: 'Store-wise option', ST_VAR_ART: 'Store-wise VAR_ART',
}
const BUCKETS = [{ v: 'DAY', label: 'Day' }, { v: 'WEEK', label: 'Week' }, { v: 'MONTH', label: 'Month' }]
const METRICS = [
  { v: 'ALLOC', label: 'Allocated' },
  { v: 'DO', label: 'DO received' },
  { v: 'CLOSED', label: 'Adhoc closed / cut' },
  { v: 'PEND', label: 'Pending at the end' },
]
const METRIC_LABEL = Object.fromEntries(METRICS.map(m => [m.v, m.label]))
// ledger column → its name on the page and the filter it sets when drilling
const KEY = {
  ST_CD: { label: 'ST_CD', filter: 'st_cd', w: 70 },
  MAJ_CAT: { label: 'MAJ_CAT', filter: 'maj_cat', w: 150 },
  GEN_ART_NUMBER: { label: 'GEN_ART', filter: 'gen_art', w: 110 },
  CLR: { label: 'CLR', filter: 'clr', w: 70 },
  ARTICLE_NUMBER: { label: 'VAR_ART', filter: 'article', w: 120 },
}
const FILTER_KEYS = ['src_rdc', 'st_cd', 'maj_cat', 'gen_art', 'clr', 'article', 'way', 'alloc_type', 'source']
// how a row was allocated (backend way_sql: source, the mode when it says more, GRT)
const WAY_SHORT = {
  'AUTO RL': 'listing, live at the store, refilled', 'AUTO TBC': 'listing, some stock, topped up',
  'AUTO TBL': 'listing, new to the store', MANUAL: 'Manual Entry', 'MANUAL GRT': 'GRT ALC', '1SZ': '1SZ Check',
}
const wayCell = (w) => (
  <span className="whitespace-nowrap">{w}{WAY_SHORT[w] && <span className="text-gray-400"> · {WAY_SHORT[w]}</span>}</span>
)
// the filter boxes: each picks from the range's distinct values (clr is set by a drill only)
const PICKERS = [
  { f: 'src_rdc', label: 'SRC RDC', unit: 'SRC RDCs', w: 'w-24', tip: 'Dispatch warehouse — ships the qty' },
  { f: 'st_cd', label: 'Store', unit: 'stores', w: 'w-24' },
  { f: 'maj_cat', label: 'MAJ_CAT', unit: 'MAJ_CATs', w: 'w-32' },
  { f: 'gen_art', label: 'GEN_ART', unit: 'GEN_ARTs', w: 'w-28' },
  { f: 'article', label: 'VAR_ART', unit: 'VAR_ARTs', w: 'w-28' },
  { f: 'way', label: 'Alloc way', unit: 'ways', w: 'w-28', tip: 'How it was allocated: AUTO RL / TBC / TBL (listing), MANUAL (Manual Entry), MANUAL GRT (GRT ALC), 1SZ · FA & CONS lines: FACONS FA / CONS (allocation session), FACONS_MANUAL FA / CONS (manual-add request), MANUAL FA / CONS (Manual Entry)' },
  { f: 'alloc_type', label: 'Type', unit: 'types', w: 'w-20' },
  { f: 'source', label: 'Source', unit: 'sources', w: 'w-20' },
]

// chart measures in a fixed order and colour (categorical slots 1–4, validated on the light
// surface; slots 3–4 sit under 3:1 on white, so the chips, tooltip table and table view carry them)
const SERIES = [
  { k: 'alloc', label: 'Allocated', col: '#eb6834', kind: 'bar', tip: 'Pieces approved in the column' },
  { k: 'do', label: 'DO received', col: '#1baf7a', kind: 'bar', tip: 'Pieces shipped by DO in the column' },
  { k: 'closed', label: 'Adhoc closed / cut', col: '#eda100', kind: 'bar', tip: 'Pieces cancelled by Adhoc Close in the column' },
  { k: 'pend_end', label: 'Pending at the end', col: '#2a78d6', kind: 'line', tip: 'Pending at the end of the column' },
]

const BANDS = [
  { key: 'MOVE', label: 'FROM → TO', head: 'bg-indigo-100 text-indigo-800', th: 'bg-indigo-50', line: 'border-l-indigo-300',
    tip: 'Pending at the start of From, what came in and went out between From and To, pending at the end of To' },
  { key: 'AGE', label: 'PENDING AT THE END — HOW OLD', head: 'bg-amber-100 text-amber-800', th: 'bg-amber-50', line: 'border-l-amber-300',
    tip: 'Pending at the end of To by days since it was approved (To minus the approved date)' },
  { key: 'TREND', label: 'TREND', head: 'bg-sky-100 text-sky-800', th: 'bg-sky-50', line: 'border-l-sky-300',
    tip: 'One column per day / week / month' },
]

const addDays = (iso, n) => {
  const d = new Date(`${iso}T00:00:00Z`)
  d.setUTCDate(d.getUTCDate() + n)
  return d.toISOString().slice(0, 10)     // a calendar date (no clock), not a shown time
}

function errText(e, fallback) {
  const d = e?.response?.data?.detail
  if (typeof d === 'string' && d.trim()) return d
  if (d && typeof d === 'object' && typeof d.detail === 'string') return d.detail
  if (typeof e?.message === 'string' && e.message) return e.message
  return fallback
}

// per-viewer chart choices (chart / table, measures) — a convenience, so storage may fail
const readPref = (k, dflt) => {
  try { const v = localStorage.getItem(CHART_PREFS + k); return v == null ? dflt : JSON.parse(v) } catch { return dflt }
}
const writePref = (k, v) => { try { localStorage.setItem(CHART_PREFS + k, JSON.stringify(v)) } catch { /* private window */ } }

// a filter's values as the API's CSV ('(blank)' = an empty key)
const csv = (v) => (Array.isArray(v) ? v.join(',') : v == null ? '' : String(v)).trim()
function filterParams(filters) {
  const p = {}
  for (const k of FILTER_KEYS) {
    const v = csv(filters?.[k])
    if (v) p[k] = v
  }
  return p
}
// the request's params: dates, level, bucket, measure + the filters that are set
const paramsOf = (view) => ({
  date_from: view.from, date_to: view.to, level: view.level, bucket: view.bucket, metric: view.metric,
  ...filterParams(view.filters),
})

// a report row's figures, as the API sends them (one list each)
const ROW_FIGS = ['opening', 'alloc', 'do', 'closed', 'closing', 'rows_pend', 'age_1', 'age_3', 'age_7', 'age_8']

// every row of the view comes column-wise (~2 lakh at VAR_ART); the table wants one object per
// row. split = the row's trend by way [[way index, values]] — one way: the trend itself
function unpackRows(d) {
  const R = d?.rows
  if (!R || Array.isArray(R)) return d
  const nb = (d.buckets || []).length
  const keys = R.keys || []
  const tw = R.tw || {}
  const rows = new Array(R.n)
  for (let i = 0; i < R.n; i++) {
    const r = { _i: i }
    for (let c = 0; c < keys.length; c++) r[`k${c + 1}`] = keys[c][i]
    for (const f of ROW_FIGS) r[f] = R[f][i]
    r.change = Math.round((R.closing[i] - R.opening[i]) * 1000) / 1000
    r.oldest = R.oldest[i]
    r.trend = R.trend.slice(i * nb, (i + 1) * nb)
    const w = R.w1[i]
    r.split = w >= 0 ? [[w, r.trend]] : w === -2 ? (tw[i] || null) : null
    rows[i] = r
  }
  return { ...d, rows }
}

const BLANK = '(blank)'
const keyText = (v) => (v === '' || v == null ? BLANK : v)
const uniq = (a) => [...new Set(a)]

// ── one trend view: fetch, totals, chart, table; the page and every drill window use it ──
function TrendView({ view, tableId, displayFrom, onDrill, onRows, compactChart, refreshTick }) {
  const [state, setState] = useState({ loading: true, data: null, error: null })
  const [elapsed, setElapsed] = useState(0)
  const reqRef = useRef(0)
  const params = useMemo(() => paramsOf(view), [view])
  const paramsKey = JSON.stringify(params)
  const lastRefresh = useRef(refreshTick)

  useEffect(() => {
    const id = ++reqRef.current
    const refresh = lastRefresh.current !== refreshTick
    lastRefresh.current = refreshTick
    setState(s => ({ loading: true, data: s.data, error: null }))
    setElapsed(0)
    const t0 = Date.now()
    const timer = setInterval(() => setElapsed(Math.round((Date.now() - t0) / 1000)), 1000)
    pendAlcAPI.trend({ ...params, ...(refresh ? { refresh: true } : {}) })
      .then(({ data }) => { if (reqRef.current === id) setState({ loading: false, data: unpackRows(data?.data), error: null }) })
      .catch(e => { if (reqRef.current === id) setState(s => ({ loading: false, data: s.data, error: errText(e, 'Trend failed') })) })
      .finally(() => clearInterval(timer))
    return () => clearInterval(timer)
  }, [paramsKey, refreshTick])   // eslint-disable-line react-hooks/exhaustive-deps

  const d = state.data
  const same = d && d.level === view.level && d.date_from === view.from && d.date_to === view.to
    && d.bucket === view.bucket && d.metric === view.metric
  return (
    <div className="space-y-2">
      {state.loading && (
        <div className="flex items-center gap-2 text-xs text-indigo-700 bg-indigo-50 border border-indigo-100 rounded px-3 py-1.5">
          <RefreshCw size={13} className="animate-spin" />
          Reading the pending ledger… {elapsed}s {elapsed >= 5 && <span className="text-indigo-400">(a full read takes 15–35 s; the same view again comes back at once)</span>}
        </div>
      )}
      {state.error && (
        <div className="text-xs text-red-700 bg-red-50 border border-red-200 rounded px-3 py-1.5">{state.error}</div>
      )}
      {d && (
        <div className={state.loading && !same ? 'opacity-50 pointer-events-none' : ''}>
          <Totals d={d} onRows={onRows} />
          <TrendChart d={d} compact={compactChart} tableId={tableId} />
          <TrendTable d={d} tableId={tableId} displayFrom={displayFrom} onDrill={onDrill} onRows={onRows} />
        </div>
      )}
    </div>
  )
}

// one slim figure of the totals strip
function Stat({ label, tip, children, tone = 'text-gray-900', onClick, card }) {
  const [at, setAt] = useState(null)
  const Tag = onClick ? 'button' : 'div'
  const hover = card ? {
    onMouseEnter: (e) => { const r = e.currentTarget.getBoundingClientRect(); setAt({ x: r.left, y: r.bottom, top: r.top }) },
    onMouseLeave: () => setAt(null),
  } : {}
  return (
    <Tag onClick={onClick} title={card ? undefined : tip} {...hover}
      className={`px-3 py-1 text-left min-w-0 ${onClick ? 'hover:bg-indigo-50 cursor-pointer' : ''}`}>
      <div className="text-[10px] leading-tight text-gray-500 whitespace-nowrap">{label}</div>
      <div className={`text-sm leading-tight font-semibold tabular-nums whitespace-nowrap ${tone} ${card ? 'underline decoration-dotted decoration-gray-400 underline-offset-2' : ''}`}>{children}</div>
      {card && at && <FloatCard at={at} width={480} className="p-2">{card}</FloatCard>}
    </Tag>
  )
}

// the card: a figure by how it was allocated (way, pcs, share)
function WayCard({ at, title, parts }) {
  const tot = parts.reduce((a, [, x]) => a + x, 0)
  return (
    <FloatCard at={at} width={340} className="p-2">
      <HoverTable title={title} head={['How allocated', 'Pcs', 'Share']} align={['left', 'right', 'right']}
        rows={parts.map(([w, x]) => [wayCell(w), fmt(x), tot ? `${Math.round((x / tot) * 100)}%` : ''])}
        foot={parts.length > 1 ? ['Total', fmt(tot), '100%'] : undefined} />
    </FloatCard>
  )
}
const spot = (e) => { const r = e.currentTarget.getBoundingClientRect(); return { x: r.left, y: r.bottom, top: r.top } }
const HOVER = 'underline decoration-dotted decoration-gray-400 underline-offset-2 cursor-default'

// a figure split by how it was allocated, shown on hover (a 0 has no card);
// split = [[way index, value per column]] (the row's own, from unpackRows)
function WayCell({ v, split, i, ways, title }) {
  const [at, setAt] = useState(null)
  const parts = (split || []).map(([w, vals]) => [ways?.[w] ?? w, Number(vals?.[i]) || 0]).filter(([, x]) => Math.abs(x) > 1e-6)
  if (!v || !parts.length) return <Fig v={v} />
  return (
    <span className={HOVER} onMouseEnter={(e) => setAt(spot(e))} onMouseLeave={() => setAt(null)}>
      <Fig v={v} />
      {at && <WayCard at={at} title={title} parts={parts} />}
    </span>
  )
}

// a TOTAL row figure: the same card over every row that passes the table's filters (summed when
// hovered — up to ~2 lakh rows)
function TotalWayCell({ v, rows, i, ways, title }) {
  const [at, setAt] = useState(null)
  const parts = useMemo(() => {
    if (!at) return null
    const by = new Map()
    for (const r of rows) {
      for (const [w, vals] of r.split || []) {
        const x = Number(vals?.[i]) || 0
        if (x) by.set(w, (by.get(w) || 0) + x)
      }
    }
    return [...by.entries()].sort((a, b) => a[0] - b[0]).map(([w, x]) => [ways?.[w] ?? w, x]).filter(([, x]) => Math.abs(x) > 1e-6)
  }, [at, rows, i, ways])
  if (!v) return <Fig v={v} />
  return (
    <span className={HOVER} onMouseEnter={(e) => setAt(spot(e))} onMouseLeave={() => setAt(null)}>
      <Fig v={v} />
      {at && parts?.length > 0 && <WayCard at={at} title={title} parts={parts} />}
    </span>
  )
}

function Totals({ d, onRows }) {
  const t = d.totals || {}
  const chg = t.change || 0
  const ways = d.ways || []
  const bw = t.by_way || {}
  const wayCard = ways.length ? (
    <HoverTable title="By how it was allocated (pcs)"
      head={['Way', 'Pending at start', '+ Allocated', '− DO', '− Adhoc closed', '= Pending at end']}
      align={['left', 'right', 'right', 'right', 'right', 'right']}
      rows={ways.map(w => [wayCell(w), fmt(bw[w]?.opening || 0), fmt(bw[w]?.alloc || 0), fmt(bw[w]?.do || 0),
        fmt(bw[w]?.closed || 0), fmt(bw[w]?.closing || 0)])}
      foot={['Total', fmt(t.opening || 0), fmt(t.alloc || 0), fmt(t.do || 0), fmt(t.closed || 0), fmt(t.closing || 0)]}
      note="Pick ways with the Alloc way filter; hover a trend figure for its own split" />
  ) : null
  return (
    <div className="flex flex-wrap bg-white border border-gray-200 rounded-lg mb-2 divide-x divide-gray-100">
      <Stat label={`Pending at start · ${fmtDate(d.date_from)}`}
        tip="Pending (allocated, not yet shipped by DO or closed) at the start of the From day">
        <Fig v={t.opening} mode="k" />
      </Stat>
      <Stat label="+ Allocated" tone="text-orange-700" tip="Pieces approved (auto + manual) between From and To" card={wayCard}>
        <Fig v={t.alloc} mode="k" />
      </Stat>
      <Stat label="− DO received" tone="text-emerald-700" tip="Pieces drawn down by DO uploads between From and To">
        <Fig v={t.do} mode="k" />
      </Stat>
      <Stat label="− Adhoc closed / cut" tone="text-amber-700" tip="Pieces cancelled by Adhoc Close (whole rows closed or QTY cut) between From and To">
        <Fig v={t.closed} mode="k" />
      </Stat>
      <Stat label={`= Pending at end · ${fmtDate(d.date_to)}`} tone="text-indigo-700"
        tip="Pending at the end of the To day = start + allocated − DO − adhoc closed; the arrow is the change against the start">
        <Fig v={t.closing} mode="k" />
        {chg !== 0 && <span className={`ml-1 text-[10px] font-medium ${chg > 0 ? 'text-red-600' : 'text-emerald-600'}`}>{chg > 0 ? '▲' : '▼'} {fk(Math.abs(chg))}</span>}
      </Stat>
      <Stat label="Rows pending at end" tone={t.rows_pend > 0 ? 'text-indigo-700 underline decoration-dotted' : 'text-gray-900'}
        onClick={t.rows_pend > 0 ? () => onRows({ title: 'Pending at the end of the range', filters: {}, which: 'PEND' }) : undefined}
        tip={t.rows_pend > 0 ? 'Open the ledger rows still pending at the end of To' : undefined}>
        {fmt(t.rows_pend)}
      </Stat>
      <Stat label="Age at end · 0–1 d · 2–3 d · 4–7 d · 8+ d"
        tip="Pending at the end of To by days since approved (To minus the approved date)">
        <span className="text-xs">{fk(t.age_1 || 0)} · {fk(t.age_3 || 0)} · {fk(t.age_7 || 0)} · <span className={t.age_8 ? 'text-red-700' : ''}>{fk(t.age_8 || 0)}</span></span>
      </Stat>
      <Stat label="Oldest pending" tip="Approve date of the oldest row still pending at the end of To">
        {t.oldest ? fmtDate(t.oldest) : '—'}
      </Stat>
    </div>
  )
}

function ChartTip({ active, payload, picked, ways }) {
  if (!active || !payload || !payload.length) return null
  const p = payload[0].payload
  // allocated by way: series ways = [[way index, allocated, DO, closed, pending at the end], …]
  const split = (p.ways || []).filter(x => x[1]).map(x => [ways?.[x[0]] ?? x[0], x[1]])
  return (
    <div className="bg-white border border-gray-200 rounded shadow-lg text-[11px]">
      <table>
        <thead><tr className="bg-gray-50"><th colSpan={2} className="px-2 py-1 text-left font-semibold text-gray-700">{p.label}</th></tr></thead>
        <tbody>
          {picked.map(s => [
            <tr key={s.k} className="border-t border-gray-100">
              <td className="px-2 py-0.5 text-gray-600"><span style={{ display: 'inline-block', width: 8, height: 8, borderRadius: 2, background: s.col, marginRight: 6 }} />{s.label}</td>
              <td className="px-2 py-0.5 text-right text-gray-900 tabular-nums">{fmt(p[s.k])}</td>
            </tr>,
            ...(s.k === 'alloc' ? split.map(([w, x]) => (
              <tr key={`alloc-${w}`}>
                <td className="pl-6 pr-2 py-0 text-gray-500">{wayCell(w)}</td>
                <td className="px-2 py-0 text-right text-gray-600 tabular-nums">{fmt(x)}</td>
              </tr>
            )) : []),
          ])}
        </tbody>
      </table>
    </div>
  )
}

// the chart card: chart or table, which measures it shows, or hidden (kept per viewer)
function TrendChart({ d, compact, tableId }) {
  const [hidden, setHidden] = useState(() => readPref('hidden', false) === true)
  const [mode, setMode] = useState(() => (readPref('mode', 'chart') === 'table' ? 'table' : 'chart'))
  const [on, setOn] = useState(() => {
    const v = readPref('series', null)
    return Array.isArray(v) ? v.filter(k => SERIES.some(s => s.k === k)) : SERIES.map(s => s.k)
  })
  const data = d.series || []
  if (!data.length) return null
  const picked = SERIES.filter(s => on.includes(s.k))
  const toggle = (k) => {
    const next = on.includes(k) ? on.filter(x => x !== k) : SERIES.map(s => s.k).filter(x => x === k || on.includes(x))
    setOn(next); writePref('series', next)
  }
  const pickMode = (m) => { setMode(m); writePref('mode', m) }
  const hide = (v) => { setHidden(v); writePref('hidden', v) }
  const per = d.bucket === 'DAY' ? 'day' : d.bucket === 'WEEK' ? 'week' : 'month'
  const height = compact ? 200 : 240
  if (hidden) {
    return (
      <div className="flex items-center gap-2 bg-white border border-gray-200 rounded-lg px-3 py-1 mb-2 text-xs">
        <span className="text-gray-500">Chart by {per} hidden</span>
        <button onClick={() => hide(false)} className="flex items-center gap-1 text-indigo-700 hover:underline">
          <Eye size={12} /> Show chart
        </button>
      </div>
    )
  }
  return (
    <div className="bg-white border border-gray-200 rounded-lg p-2 mb-2">
      <div className="flex flex-wrap items-center gap-2 px-1 mb-1">
        <div className="text-xs font-semibold text-gray-700 mr-auto">By {per} (pcs)</div>
        <div className="flex flex-wrap gap-1" role="group" aria-label="Measures shown">
          {SERIES.map(s => {
            const sel = on.includes(s.k)
            return (
              <button key={s.k} onClick={() => toggle(s.k)} aria-pressed={sel} title={`${sel ? 'Hide' : 'Show'} — ${s.tip}`}
                className={`flex items-center gap-1 px-2 py-0.5 rounded-full border text-[11px] ${sel ? 'border-gray-300 bg-white text-gray-800' : 'border-gray-200 bg-gray-50 text-gray-400'}`}>
                <span style={{ display: 'inline-block', width: 10, height: s.kind === 'line' ? 3 : 10, borderRadius: 2, background: sel ? s.col : '#d1d5db' }} />
                {s.label}
              </button>
            )
          })}
        </div>
        <div className="flex rounded border border-gray-300 overflow-hidden text-[11px]" role="group" aria-label="Chart or table">
          {[['chart', BarChart3, 'Chart'], ['table', Table2, 'Table']].map(([m, Icon, l]) => (
            <button key={m} onClick={() => pickMode(m)} aria-pressed={mode === m}
              className={`flex items-center gap-1 px-2 py-0.5 ${mode === m ? 'bg-indigo-600 text-white' : 'bg-white text-gray-600 hover:bg-gray-50'}`}>
              <Icon size={12} />{l}
            </button>
          ))}
        </div>
        <button onClick={() => hide(true)} title="Hide the chart — the table moves up (kept for next time)"
          className="flex items-center gap-1 px-2 py-0.5 rounded border border-gray-300 bg-white text-[11px] text-gray-600 hover:bg-gray-50">
          <EyeOff size={12} /> Hide chart
        </button>
      </div>
      {!picked.length ? (
        <div className="text-xs text-gray-400 text-center py-6">Pick a measure above to show it</div>
      ) : mode === 'chart' ? (
        <div style={{ height }}>
          <ResponsiveContainer width="100%" height="100%">
            <ComposedChart data={data} margin={{ top: 6, right: 12, left: 4, bottom: 0 }} barGap={2} barCategoryGap="18%">
              <CartesianGrid stroke="#eef0f3" vertical={false} />
              <XAxis dataKey="label" tick={{ fontSize: 10, fill: '#6b7280' }} tickLine={false} axisLine={{ stroke: '#e5e7eb' }} interval="preserveStartEnd" minTickGap={8} />
              <YAxis tick={{ fontSize: 10, fill: '#6b7280' }} tickLine={false} axisLine={false} width={48} tickFormatter={v => fk(v)} />
              <Tooltip content={<ChartTip picked={picked} ways={d.ways} />} cursor={{ fill: 'rgba(99,102,241,0.06)' }} />
              {picked.filter(s => s.kind === 'bar').map(s => (
                <Bar key={s.k} dataKey={s.k} name={s.label} fill={s.col} radius={[4, 4, 0, 0]} maxBarSize={22} isAnimationActive={false} />
              ))}
              {picked.some(s => s.k === 'pend_end') && (
                <Line dataKey="pend_end" name="Pending at the end" stroke={SERIES[3].col} strokeWidth={2} isAnimationActive={false}
                  dot={{ r: 4, fill: SERIES[3].col, stroke: '#fff', strokeWidth: 2 }} activeDot={{ r: 5, stroke: '#fff', strokeWidth: 2 }} />
              )}
            </ComposedChart>
          </ResponsiveContainer>
        </div>
      ) : (
        <SeriesTable d={d} picked={picked} tableId={tableId} height={height} />
      )}
    </div>
  )
}

// the chart's figures as a table: one row per day / week / month
function SeriesTable({ d, picked, tableId, height }) {
  const canExport = useAuthStore(s => s.can)(PAGE, 'EXPORT')
  const rows = useMemo(() => (d.series || []).map((s, i) => ({ ...s, from: d.buckets?.[i]?.from, to: d.buckets?.[i]?.to })), [d])
  const columns = useMemo(() => {
    const date = (k, label) => ({ key: k, label, w: 96, nofilter: true, value: r => r[k] || '', render: r => (r[k] ? fmtDate(r[k]) : '') })
    const head = d.bucket === 'DAY'
      ? [date('from', 'Day')]
      : [{ key: 'label', label: d.bucket === 'WEEK' ? 'Week' : 'Month', w: 120 }, date('from', 'From'), date('to', 'To')]
    const cols = [...head]
    for (const s of picked) cols.push({ key: s.k, label: s.label, tip: s.tip, align: 'right', w: 104 })
    return cols
  }, [d.bucket, picked])
  const totals = useCallback((shown) => {
    const out = {}
    for (const c of columns) {
      if (c.align !== 'right' || c.key === 'pend_end') continue
      out[c.key] = shown.reduce((a, r) => a + (Number(r[c.key]) || 0), 0)
    }
    return out
  }, [columns])
  return (
    <GhTable id={`${tableId}-series`} displayFrom="trend" prefsPrefix={PREFS} exportPage={PAGE} wrapHeader compact
      rows={rows} columns={columns} totals={totals} rowKey={r => r.b}
      csvName={canExport ? `PENDING_TREND_BY_${d.bucket}_${d.date_from}_${d.date_to}.csv` : undefined}
      defaultSort={{ key: 'from', dir: 'asc' }} maxHeight={`${height + 40}px`} emptyText="No columns in this range" />
  )
}

// ── a filter box: the range's distinct values with their rows + pending, a search, ticks ──
const SHOW_MAX = 300

function ValuePicker({ label, unit, tip, w, list, selected, onChange, loading, othersOn }) {
  const [open, setOpen] = useState(false)
  const [q, setQ] = useState('')
  const [right, setRight] = useState(false)
  const ref = useRef(null)
  useEffect(() => {
    if (!open) return undefined
    const out = (e) => { if (ref.current && !ref.current.contains(e.target)) setOpen(false) }
    const esc = (e) => { if (e.key === 'Escape') setOpen(false) }
    document.addEventListener('mousedown', out)
    document.addEventListener('keydown', esc)
    return () => { document.removeEventListener('mousedown', out); document.removeEventListener('keydown', esc) }
  }, [open])
  const toggleOpen = () => {
    if (!open && ref.current) setRight(ref.current.getBoundingClientRect().left + 340 > window.innerWidth)
    setOpen(o => !o)
    setQ('')
  }

  const values = list?.values || []
  const sel = new Set(selected)
  const listed = values.map(r => [keyText(r[0]), r[1], r[2]])
  const known = new Set(listed.map(r => r[0]))
  // a value ticked that the other filters took away stays, with 0, so it can be unticked
  const all = [...selected.filter(v => !known.has(v)).map(v => [v, 0, 0]), ...listed]
  const typed = q.split(/[\s,;]+/).map(t => t.trim()).filter(Boolean)
  const ql = q.trim().toLowerCase()
  const typedSet = new Set(typed.map(t => t.toLowerCase()))
  const matches = (!ql ? all
    : typed.length > 1 ? all.filter(r => typedSet.has(r[0].toLowerCase()))
      : all.filter(r => r[0].toLowerCase().includes(ql)))
    .slice().sort((a, b) => (sel.has(b[0]) - sel.has(a[0])))      // ticked first, then A–Z
  const shown = matches.slice(0, SHOW_MAX)
  const lower = new Map(all.map(r => [r[0].toLowerCase(), r[0]]))
  const notListed = typed.filter(t => !lower.has(t.toLowerCase()))
  const toggle = (v) => onChange(sel.has(v) ? selected.filter(x => x !== v) : [...selected, v])
  const text = !selected.length ? 'All' : selected.length === 1 ? selected[0] : `${selected.length} picked`

  return (
    <div ref={ref} className="relative">
      <label className="block text-[10px] font-semibold text-gray-500 mb-0.5" title={tip}>{label}</label>
      <button type="button" onClick={toggleOpen} title={selected.length ? selected.join(', ') : `All ${unit}`}
        className={`${w} flex items-center gap-1 border rounded px-2 py-1 text-xs text-left bg-white ${selected.length ? 'border-indigo-400 text-indigo-800' : 'border-gray-300 text-gray-500'} focus:outline-none focus:border-indigo-400`}>
        <span className="flex-1 truncate">{text}</span>
        <ChevronDown size={12} className="shrink-0 text-gray-400" />
      </button>
      {open && (
        <div className="absolute z-40 mt-1 bg-white border border-gray-200 rounded-lg shadow-xl text-xs"
          style={{ width: 340, maxWidth: 'calc(100vw - 24px)', ...(right ? { right: 0 } : { left: 0 }) }}>
          <div className="p-2 border-b border-gray-100">
            <div className="flex items-center gap-1 border border-gray-300 rounded px-2 focus-within:border-indigo-400">
              <Search size={12} className="text-gray-400" />
              <input autoFocus value={q} onChange={e => setQ(e.target.value)}
                placeholder={`Search ${list ? fmt(list.total) : ''} ${unit}${list?.capped ? ' — or paste codes' : ''}`}
                className="flex-1 py-1 text-xs focus:outline-none" />
              {q && <button onClick={() => setQ('')} aria-label="Clear the search" className="text-gray-400 hover:text-gray-700"><X size={12} /></button>}
            </div>
            <div className="text-[10px] text-gray-500 mt-1">
              {loading && <span className="text-indigo-600"><RefreshCw size={10} className="inline animate-spin mr-1" />updating… · </span>}
              {othersOn && 'Only values left by the other filters · '}
              {!list ? 'Reading the values…'
                : list.capped ? `The ${fmt(values.length)} with the most pending of ${fmt(list.total)} — any other code can still be typed`
                  : `${fmt(list.total)} ${unit} in the range`}
            </div>
          </div>
          {list?.capped && notListed.length > 0 && (   // only a cut list can miss a real code
            <button onClick={() => { onChange(uniq([...selected, ...typed.map(t => lower.get(t.toLowerCase()) || t)])); setQ('') }}
              className="w-full text-left px-2 py-1.5 border-b border-gray-100 text-indigo-700 hover:bg-indigo-50">
              Use {notListed.length === 1 && typed.length === 1 ? `"${notListed[0]}"` : `the ${typed.length} typed values`}{notListed.length ? ` (${notListed.length} not in the list)` : ''}
            </button>
          )}
          <div className="max-h-72 overflow-auto">
            <table className="w-full">
              <thead className="sticky top-0 bg-gray-50 text-[10px] text-gray-500">
                <tr>
                  <th className="w-6" />
                  <th className="text-left font-semibold px-1 py-1">{label}</th>
                  <th className="text-right font-semibold px-1 py-1" title="Ledger rows in the range">Rows</th>
                  <th className="text-right font-semibold px-2 py-1" title="Pending at the end of To">Pending at end</th>
                </tr>
              </thead>
              <tbody>
                {shown.map(r => (
                  <tr key={r[0]} onClick={() => toggle(r[0])}
                    className={`cursor-pointer border-t border-gray-50 ${sel.has(r[0]) ? 'bg-indigo-50' : 'hover:bg-gray-50'}`}>
                    <td className="pl-2"><input type="checkbox" readOnly checked={sel.has(r[0])} className="align-middle" /></td>
                    <td className="px-1 py-0.5 break-all">{r[0]}</td>
                    <td className="px-1 py-0.5 text-right tabular-nums text-gray-500">{fmt(r[1])}</td>
                    <td className="px-2 py-0.5 text-right tabular-nums">{r[2] ? fk(r[2]) : '0'}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            {matches.length > SHOW_MAX && <div className="px-2 py-1 text-[10px] text-gray-500">{fmt(SHOW_MAX)} of {fmt(matches.length)} shown — type to narrow</div>}
            {list && !matches.length && <div className="px-2 py-2 text-gray-400">No value matches</div>}
          </div>
          <div className="flex items-center gap-2 px-2 py-1.5 border-t border-gray-100">
            {ql && matches.length > 1 && matches.length <= SHOW_MAX && (
              <button onClick={() => onChange(uniq([...selected, ...matches.map(r => r[0])]))} className="text-indigo-700 hover:underline">Tick all {matches.length} shown</button>
            )}
            <button onClick={() => onChange([])} disabled={!selected.length} className="text-gray-600 hover:underline disabled:opacity-40">Clear</button>
            <span className="flex-1 text-right text-[10px] text-gray-400">{selected.length ? `${selected.length} picked` : 'none picked = all'}</span>
            <button onClick={() => setOpen(false)} className="px-2 py-0.5 rounded bg-indigo-600 text-white">Done</button>
          </div>
        </div>
      )}
    </div>
  )
}

// the filter lists for the form's dates + filters (each list cascades on the others)
function useFilterValues(form) {
  const [state, setState] = useState({ loading: true, data: null, error: null })
  const reqRef = useRef(0)
  const params = { date_from: form.from, date_to: form.to, ...filterParams(form.filters) }
  const key = JSON.stringify(params)
  useEffect(() => {
    if (!form.from || !form.to || form.from > form.to) return undefined
    const id = ++reqRef.current
    setState(s => ({ ...s, loading: true, error: null }))
    const t = setTimeout(() => {
      pendAlcAPI.trendValues(params)
        .then(({ data }) => { if (reqRef.current === id) setState({ loading: false, data: data?.data, error: null }) })
        .catch(e => { if (reqRef.current === id) setState(s => ({ loading: false, data: s.data, error: errText(e, 'The filter lists failed') })) })
    }, 600)
    return () => clearTimeout(t)
  }, [key])   // eslint-disable-line react-hooks/exhaustive-deps
  return state
}

function TrendTable({ d, tableId, displayFrom, onDrill, onRows }) {
  const canExport = useAuthStore(s => s.can)(PAGE, 'EXPORT')   // the CSV only for holders of Download CSV
  const keyCols = d.key_cols || []
  const filtersOf = useCallback((r) => Object.fromEntries(keyCols.map((c, i) => [KEY[c].filter, keyText(r[`k${i + 1}`])])), [keyCols])
  const titleOf = useCallback((r) => keyCols.map((c, i) => `${KEY[c].label} ${keyText(r[`k${i + 1}`])}`).join(' · '), [keyCols])

  const columns = useMemo(() => {
    const cols = keyCols.map((c, i) => ({
      key: `k${i + 1}`, label: KEY[c].label, w: KEY[c].w,
      value: r => keyText(r[`k${i + 1}`]),
      render: r => (
        <button className="text-indigo-700 hover:underline text-left"
          title={!d.next_level ? 'Open the ledger rows of this store × article' : d.level.startsWith('ST_') ? `Open ${LEVEL_LABEL[d.next_level]} for this row` : 'Open it store-wise'}
          onClick={() => (d.next_level
            ? onDrill({ level: d.next_level, filters: filtersOf(r), title: titleOf(r) })
            : onRows({ title: titleOf(r), filters: filtersOf(r), which: 'ALL' }))}>
          {keyText(r[`k${i + 1}`])}
        </button>
      ),
    }))
    const num = (key, label, tip, band, w = 88) => ({ key, label, tip, band, align: 'right', w })
    cols.push(
      num('opening', 'Pending at start', `Pending at the start of ${fmtDate(d.date_from)}`, 'MOVE'),
      num('alloc', '+ Allocated', 'Approved between From and To', 'MOVE'),
      num('do', '− DO', 'Shipped by DO between From and To', 'MOVE'),
      num('closed', '− Adhoc closed', 'Cancelled by Adhoc Close (closed or QTY cut) between From and To', 'MOVE'),
      num('closing', 'Pending at end', `Pending at the end of ${fmtDate(d.date_to)}`, 'MOVE'),
      { ...num('change', 'Change', 'Pending at the end minus pending at the start', 'MOVE', 80),
        render: r => <Fig v={r.change} className={r.change > 0 ? 'text-red-700' : r.change < 0 ? 'text-emerald-700' : ''} /> },
      { ...num('rows_pend', 'Rows pending', 'Ledger rows still pending at the end of To — click to open them', 'AGE', 74),
        render: r => (r.rows_pend > 0
          ? <button className="text-indigo-700 hover:underline tabular-nums" onClick={() => onRows({ title: titleOf(r), filters: filtersOf(r), which: 'PEND' })}><Fig v={r.rows_pend} /></button>
          : <span>0</span>) },
      { key: 'oldest', label: 'Oldest pending', band: 'AGE', w: 96,
        tip: 'Approve date of the oldest row still pending at the end of To (filter: pick dates, or type one)',
        value: r => (r.oldest ? r.oldest.slice(0, 10) : ''), render: r => (r.oldest ? fmtDate(r.oldest) : '') },
      num('age_1', '0–1 day', 'Pending at the end, approved 0–1 day before To', 'AGE', 70),
      num('age_3', '2–3 days', 'Pending at the end, approved 2–3 days before To', 'AGE', 70),
      num('age_7', '4–7 days', 'Pending at the end, approved 4–7 days before To', 'AGE', 70),
      num('age_8', '8+ days', 'Pending at the end, approved 8 or more days before To', 'AGE', 70),
    )
    ;(d.buckets || []).forEach((b, i) => cols.push({
      key: `t${i}`, label: b.label, align: 'right', band: 'TREND', w: 72,
      tip: `${METRIC_LABEL[d.metric]} — ${b.from === b.to ? fmtDate(b.from) : `${fmtDate(b.from)} to ${fmtDate(b.to)}`} (hover a figure: how it was allocated)`,
      value: r => r.trend?.[i] ?? 0,
      render: r => <WayCell v={r.trend?.[i] ?? 0} split={r.split} i={i} ways={d.ways}
        title={`${titleOf(r)} · ${b.label} · ${METRIC_LABEL[d.metric]}`} />,
    }))
    return cols
  }, [d, keyCols, onDrill, onRows, filtersOf, titleOf])

  const bands = useMemo(() => BANDS.map(b => (b.key === 'TREND'
    ? { ...b, label: `TREND — ${METRIC_LABEL[d.metric].toUpperCase()}` } : b)), [d.metric])

  // the TOTAL row over every row that passes the table's filters: numbers (GhTable draws them in
  // Display › Numbers like the cells); a trend figure has the by-way hover too
  const totals = useCallback((shown) => {
    const figs = ['opening', 'alloc', 'do', 'closed', 'closing', 'change', 'rows_pend', 'age_1', 'age_3', 'age_7', 'age_8']
    const nb = (d.buckets || []).length
    const f = new Array(figs.length).fill(0), t = new Array(nb).fill(0)
    for (const r of shown) {
      for (let j = 0; j < figs.length; j++) f[j] += Number(r[figs[j]]) || 0
      for (let i = 0; i < nb; i++) t[i] += Number(r.trend?.[i]) || 0
    }
    const out = Object.fromEntries(figs.map((k, j) => [k, Math.round(f[j] * 1000) / 1000]))
    ;(d.buckets || []).forEach((b, i) => {
      out[`t${i}`] = <TotalWayCell v={Math.round(t[i] * 1000) / 1000} rows={shown} i={i} ways={d.ways}
        title={`TOTAL of ${fmt(shown.length)} rows · ${b.label} · ${METRIC_LABEL[d.metric]}`} />
    })
    return out
  }, [d.buckets, d.ways, d.metric])

  return (
    <div>
      {d.truncated && (
        <div className="text-[11px] text-amber-800 bg-amber-50 border border-amber-200 rounded px-2 py-1 mb-1">
          This view has {fmt(d.keys_total)} rows — more than the {fmt(d.max_keys)} a table holds, so it shows the {fmt(d.rows.length)} with the most pending at the end (the KPIs and chart count all of them). Pick fewer days or a filter to see every row.
        </div>
      )}
      <GhTable id={tableId} displayFrom={displayFrom} prefsPrefix={PREFS} exportPage={PAGE} wrapHeader compact stickyFirst
        rows={d.rows || []} columns={columns} bands={bands} totals={totals}
        rowKey={r => keyCols.map((_, i) => r[`k${i + 1}`]).join('|')}
        csvName={canExport ? `PENDING_TREND_${d.level}_${d.date_from}_${d.date_to}.csv` : undefined}
        defaultSort={{ key: 'closing', dir: 'desc' }} maxHeight="60vh"
        emptyText="Nothing allocated, shipped or pending in this range for these filters" />
    </div>
  )
}

// ── a window over the page: a drill (next level) or the ledger rows ─────────
function Modal({ title, sub, onClose, children, depth }) {
  useEffect(() => {
    const k = (e) => { if (e.key === 'Escape') onClose() }
    window.addEventListener('keydown', k)
    return () => window.removeEventListener('keydown', k)
  }, [onClose])
  return (
    <div style={{ position: 'fixed', inset: 0, background: 'rgba(15,23,42,.35)', zIndex: 50 + depth,
                  display: 'flex', alignItems: 'center', justifyContent: 'center', padding: 12 }}
         onMouseDown={e => { if (e.target === e.currentTarget) onClose() }}>
      <div className="bg-white rounded-lg shadow-xl w-full flex flex-col" style={{ maxWidth: 1500, maxHeight: '94vh' }}>
        <div className="flex items-start gap-2 px-3 py-2 border-b border-gray-200">
          <div className="flex-1 min-w-0">
            <div className="text-sm font-semibold text-gray-800 truncate">{title}</div>
            {sub && <div className="text-[11px] text-gray-500">{sub}</div>}
          </div>
          <button onClick={onClose} aria-label="Close" className="text-gray-400 hover:text-gray-700"><X size={16} /></button>
        </div>
        <div className="overflow-auto p-3">{children}</div>
      </div>
    </div>
  )
}

const STATUS = {
  OPEN: { label: 'Open', cls: 'text-indigo-700' },
  SHIPPED: { label: 'Shipped (DO)', cls: 'text-emerald-700' },
  ADHOC_CLOSED: { label: 'Adhoc closed', cls: 'text-amber-700' },
}
const ROWS_SORT = { key: 'approved_at', dir: 'asc' }

// GhTable in server mode: column filters, the search and the sort go to the server, which applies
// them to every row of the range and sends the first 5,000 in that order with each column's value
// list (cascading) and the totals of all rows that pass
function RowsView({ view, which: whichIn }) {
  const canExport = useAuthStore(s => s.can)(PAGE, 'EXPORT')
  const [which, setWhich] = useState(whichIn || 'ALL')
  const [colFilters, setColFilters] = useState({})
  const [search, setSearch] = useState('')
  const [sort, setSortRaw] = useState(ROWS_SORT)
  const setSort = useCallback((u) => setSortRaw(s => (typeof u === 'function' ? u(s) : u) || ROWS_SORT), [])
  const [state, setState] = useState({ loading: true, data: null, error: null })
  const [elapsed, setElapsed] = useState(0)
  const reqRef = useRef(0)
  const params = useMemo(() => {
    const p = paramsOf(view)
    delete p.level; delete p.bucket; delete p.metric
    const on = Object.fromEntries(Object.entries(colFilters).filter(([, f]) => filterActive(f)))
    return {
      ...p, which, values: true, sort_key: sort.key, sort_dir: sort.dir,
      ...(Object.keys(on).length ? { cols: JSON.stringify(on) } : {}),
      ...(search.trim() ? { q: search.trim() } : {}),
    }
  }, [view, which, colFilters, search, sort])
  const key = JSON.stringify(params)
  useEffect(() => {
    const id = ++reqRef.current
    setState(s => ({ loading: true, data: s.data, error: null }))
    setElapsed(0)
    let timer
    const wait = setTimeout(() => {      // let typing in a filter or the search box settle first
      const t0 = Date.now()
      timer = setInterval(() => setElapsed(Math.round((Date.now() - t0) / 1000)), 1000)
      pendAlcAPI.trendRows(params)
        .then(({ data }) => { if (reqRef.current === id) setState({ loading: false, data: data?.data, error: null }) })
        .catch(e => { if (reqRef.current === id) setState(s => ({ loading: false, data: s.data, error: errText(e, 'Rows failed') })) })
        .finally(() => clearInterval(timer))
    }, 450)
    return () => { clearTimeout(wait); clearInterval(timer) }
  }, [key])   // eslint-disable-line react-hooks/exhaustive-deps

  const cols = useMemo(() => {
    const ts = (k, label, tip, w = 128) => ({ key: k, label, tip: `${tip} (sorts over every row)`, w, nofilter: true,
      value: r => r[k] || '', render: r => <span className="text-xs">{r[k] ? fmtDateTime(r[k], { seconds: false, label: false }) : ''}</span> })
    const num = (k, label, tip, w = 74) => ({ key: k, label, tip, align: 'right', w })
    return [
      // an ID, not a quantity: never in k / lakhs, no separators
      { key: 'pend_alc_id', label: 'Pending row ID', align: 'right', w: 90, tip: 'ARS_PEND_ALC.ID',
        render: r => <span>{r.pend_alc_id}</span> },
      { key: 'session_id', label: 'Session', w: 160 },
      { key: 'way', label: 'Alloc way', w: 92, tip: 'How it was allocated: AUTO RL / TBC / TBL (listing), MANUAL (Manual Entry), MANUAL GRT (GRT ALC), 1SZ · FA & CONS lines: FACONS FA / CONS (allocation session), FACONS_MANUAL FA / CONS (manual-add request), MANUAL FA / CONS (Manual Entry)' },
      { key: 'source', label: 'Source', w: 64 },
      { key: 'alloc_type', label: 'Type', w: 56 },
      { key: 'alloc_mode', label: 'Mode', w: 56 },
      { key: 'src_rdc', label: 'SRC RDC', w: 64, tip: 'Dispatch warehouse — ships the qty' },
      { key: 'rdc', label: 'Store RDC', w: 64, tip: "The store's own warehouse" },
      { key: 'st_cd', label: 'ST_CD', w: 60 },
      { key: 'maj_cat', label: 'MAJ_CAT', w: 130 },
      { key: 'gen_art', label: 'GEN_ART', w: 100 },
      { key: 'clr', label: 'CLR', w: 60 },
      { key: 'article', label: 'VAR_ART', w: 110 },
      ts('approved_at', 'Approved (IST)', 'When the allocation was approved (pending starts)'),
      num('alloc_orig', 'Allocated', 'Pieces approved (before any adhoc QTY cut)'),
      num('cut', 'Adhoc cut', 'Pieces cancelled by an adhoc close QTY that left the row open (since From)'),
      num('do_qty', 'DO qty', 'Pieces shipped by DO'),
      ts('do_at', 'DO (IST)', 'Last DO upload on this row'),
      { key: 'do_number', label: 'DO no.', w: 90 },
      num('bdc_qty', 'BDC qty', 'Pieces sent to SAP on a BDC (audit)'),
      ts('bdc_at', 'BDC (IST)', 'Last BDC on this row'),
      { key: 'status', label: 'Status now', w: 96,
        render: r => <span className={STATUS[r.status_code]?.cls}>{r.status}</span> },
      ts('closed_at', 'Closed (IST)', 'Shipped: the DO that completed it · Adhoc closed: the adhoc close'),
      num('pend_end', 'Pending at end', 'Pending at the end of To'),
      num('pend_now', 'Pending now', 'Pending today'),
      num('days', 'Days pending', 'Days from approve to shipped / closed, or to the end of To while still pending', 64),
      { key: 'remarks', label: 'Remarks', w: 200 },
    ]
  }, [])
  const d = state.data
  // the TOTAL row: every row that passes, not only the ones sent
  const totals = useCallback(() => {
    const t = d?.totals || {}
    return Object.fromEntries(['alloc_orig', 'cut', 'do_qty', 'bdc_qty', 'pend_end', 'pend_now'].map(k => [k, t[k] || 0]))
  }, [d])
  const valuesOf = useCallback((k) => {
    const v = d?.values?.[k]
    if (!v) return null
    return {
      values: v.values, counts: v.counts,
      note: v.capped
        ? `The ${fmt(v.values.length)} values with the most rows, of ${fmt(v.total)} — type in the box to filter every row`
        : `Row counts over every row, not only the ${fmt(d.rows.length)} shown`,
    }
  }, [d])
  const server = useMemo(() => ({ total: d?.rows_total ?? 0, valuesOf }), [d, valuesOf])
  return (
    <div className="space-y-2">
      <div className="flex flex-wrap items-center gap-2 text-xs">
        <span className="text-gray-500">Show</span>
        {[['ALL', 'Every row in the range'], ['PEND', 'Pending at the end of To']].map(([v, l]) => (
          <button key={v} onClick={() => setWhich(v)}
            className={`px-2 py-1 rounded border ${which === v ? 'bg-indigo-600 text-white border-indigo-600' : 'bg-white text-gray-700 border-gray-300 hover:border-indigo-300'}`}>{l}</button>
        ))}
        {d && <span className="text-gray-500">{fmt(d.rows_total)} rows match · pending at the end {fmt(d.pend_end_total)} pcs</span>}
      </div>
      {state.loading && (
        <div className="flex items-center gap-2 text-xs text-indigo-700 bg-indigo-50 border border-indigo-100 rounded px-3 py-1.5">
          <RefreshCw size={13} className="animate-spin" /> Filtering and sorting every row on the server… {elapsed}s
        </div>
      )}
      {state.error && <div className="text-xs text-red-700 bg-red-50 border border-red-200 rounded px-3 py-1.5">{state.error}</div>}
      {d && d.truncated && (
        <div className="text-[11px] text-amber-800 bg-amber-50 border border-amber-200 rounded px-2 py-1">
          Showing the first {fmt(d.rows.length)} of {fmt(d.rows_total)} rows in this order. Column filters, the search and the sort run over all {fmt(d.rows_total)} rows; the TOTAL row counts all of them too.
        </div>
      )}
      <div className={state.loading && d ? 'opacity-60' : ''}>
        <GhTable id="rows" displayFrom="trend" prefsPrefix={PREFS} exportPage={PAGE} wrapHeader compact
          rows={d?.rows || []} columns={cols} totals={totals} rowKey={r => r.pend_alc_id}
          filters={colFilters} onFilters={setColFilters} search={search} onSearch={setSearch}
          sortState={sort} onSortState={setSort} server={server}
          csvName={canExport && d ? `PENDING_ROWS_${d.date_from}_${d.date_to}.csv` : undefined}
          maxHeight="66vh"
          emptyText={!d ? 'Reading…' : which === 'PEND' ? 'Nothing pending at the end of To for these filters' : 'No rows for these filters'} />
      </div>
    </div>
  )
}

// ── the page ─────────────────────────────────────────────────────────────
const blankFilters = { src_rdc: [], st_cd: [], maj_cat: [], gen_art: [], clr: [], article: [], way: [], alloc_type: [], source: [] }

export default function PendAlcTrendPage() {
  const today = todayIst()
  const [form, setForm] = useState({ from: addDays(today, -13), to: today, level: 'MAJ_CAT', bucket: 'DAY', metric: 'ALLOC', filters: blankFilters })
  const [view, setView] = useState(form)
  const [refreshTick, setRefreshTick] = useState(0)
  const [stack, setStack] = useState([])   // windows over the page: { kind: 'drill' | 'rows', view, title, which }
  const lists = useFilterValues(form)

  const set = (patch) => setForm(f => ({ ...f, ...patch }))
  const setF = (patch) => setForm(f => ({ ...f, filters: { ...f.filters, ...patch } }))
  const show = (patch = {}) => { const next = { ...form, ...patch }; setForm(next); setView(next) }
  const preset = (days) => show({ from: addDays(today, -(days - 1)), to: today })
  const thisMonth = () => show({ from: `${today.slice(0, 8)}01`, to: today })

  // a drill / rows window keeps the page's dates, group-by, measure and filters, plus the row's key
  const openDrill = useCallback((base) => ({ level, filters, title }) => {
    setStack(s => [...s, { kind: 'drill', title, view: { ...base, level, filters: { ...base.filters, ...filters } } }])
  }, [])
  const openRows = useCallback((base) => ({ title, filters, which }) => {
    setStack(s => [...s, { kind: 'rows', title, which, view: { ...base, filters: { ...base.filters, ...filters } } }])
  }, [])
  const pageDrill = useMemo(() => openDrill(view), [openDrill, view])
  const pageRows = useMemo(() => openRows(view), [openRows, view])
  const close = useCallback(() => setStack(s => s.slice(0, -1)), [])

  const dirty = JSON.stringify(form) !== JSON.stringify(view)
  const setKeys = FILTER_KEYS.filter(k => csv(form.filters[k]))
  const inp = 'border border-gray-300 rounded px-2 py-1 text-xs focus:outline-none focus:border-indigo-400'
  const lab = 'block text-[10px] font-semibold text-gray-500 mb-0.5'
  const rangeText = `${fmtDate(view.from)} to ${fmtDate(view.to)}`
  const btn = 'px-2 py-1 text-[11px] rounded border border-gray-300 bg-white hover:border-indigo-300'

  return (
    <div className="p-3 space-y-2">
      <div className="flex flex-wrap items-baseline gap-x-2 gap-y-0.5">
        <TrendingUp size={18} className="text-indigo-600 self-center" />
        <h1 className="text-base font-bold text-gray-900">Pending Trend</h1>
        <p className="text-[11px] text-gray-500 min-w-0">
          Pending at the start + allocated − DO − adhoc closed = pending at the end, day by day. Click a MAJ_CAT, option or VAR_ART to see it store-wise;
          click a row count for each pending row's life.
        </p>
      </div>

      {/* the filters — one block above the chart */}
      <div className="bg-white border border-gray-200 rounded-lg px-3 py-2">
        <div className="flex flex-wrap items-end gap-2">
          <div><label className={lab}>From</label>
            <input type="date" className={inp} value={form.from} max={form.to} onChange={e => set({ from: e.target.value })} /></div>
          <div><label className={lab}>To</label>
            <input type="date" className={inp} value={form.to} min={form.from} max={today} onChange={e => set({ to: e.target.value })} /></div>
          <div className="flex gap-1 pb-0.5">
            {[[7, '7 d'], [14, '14 d'], [30, '30 d']].map(([n, l]) => (
              <button key={n} onClick={() => preset(n)} className={btn}>{l}</button>
            ))}
            <button onClick={thisMonth} className={btn}>This month</button>
          </div>
          <div><label className={lab}>Level</label>
            <select className={inp} value={form.level} onChange={e => show({ level: e.target.value })}>
              {LEVELS.map(l => <option key={l.v} value={l.v}>{l.label}</option>)}
            </select></div>
          <div><label className={lab}>Columns by</label>
            <select className={inp} value={form.bucket} onChange={e => show({ bucket: e.target.value })}>
              {BUCKETS.map(b => <option key={b.v} value={b.v}>{b.label}</option>)}
            </select></div>
          <div><label className={lab}>Trend columns show</label>
            <select className={inp} value={form.metric} onChange={e => show({ metric: e.target.value })}>
              {METRICS.map(m => <option key={m.v} value={m.v}>{m.label}</option>)}
            </select></div>
          {PICKERS.map(p => (
            <ValuePicker key={p.f} label={p.label} unit={p.unit} tip={p.tip} w={p.w}
              list={lists.data?.fields?.[p.f]} loading={lists.loading}
              selected={Array.isArray(form.filters[p.f]) ? form.filters[p.f] : (csv(form.filters[p.f]) ? csv(form.filters[p.f]).split(',') : [])}
              onChange={v => setF({ [p.f]: v })} othersOn={setKeys.some(k => k !== p.f)} />
          ))}
          {setKeys.length > 0 && (
            <button onClick={() => setForm(f => ({ ...f, filters: blankFilters }))} className={`${btn} mb-0.5`} title="Clear every filter">Clear filters</button>
          )}
          <button onClick={() => show()} disabled={!form.from || !form.to || form.from > form.to}
            className={`flex items-center gap-1 px-3 py-1.5 rounded text-xs font-semibold text-white ${dirty ? 'bg-indigo-600 hover:bg-indigo-700' : 'bg-indigo-400 hover:bg-indigo-500'} disabled:opacity-40`}>
            <Play size={12} /> Show
          </button>
          <button onClick={() => { setView(form); setRefreshTick(t => t + 1) }} title="Read the ledger again (the same view is otherwise kept for 10 minutes)"
            className="flex items-center gap-1 px-2 py-1.5 rounded text-xs border border-gray-300 bg-white hover:border-indigo-300 text-gray-700">
            <RefreshCw size={12} /> Refresh
          </button>
        </div>
        {(dirty || lists.error || (lists.loading && !lists.data)) && (
          <div className="flex flex-wrap gap-x-3 text-[11px] mt-1">
            {dirty && <span className="text-amber-700">Filters changed — press Show.</span>}
            {lists.loading && !lists.data && <span className="text-indigo-600"><RefreshCw size={10} className="inline animate-spin mr-1" />Reading the filter values (about 15 s)…</span>}
            {lists.error && <span className="text-red-700">Filter values: {lists.error}</span>}
          </div>
        )}
      </div>

      <TrendView view={view} tableId="trend" onDrill={pageDrill} onRows={pageRows} refreshTick={refreshTick} />

      {stack.map((w, i) => (
        <Modal key={i} depth={i} onClose={close}
          title={w.kind === 'drill' ? `${w.title} › ${LEVEL_LABEL[w.view.level]}` : `${w.title} › pending rows`}
          sub={`${rangeText}${w.kind === 'drill' ? ` · trend columns: ${METRIC_LABEL[w.view.metric]} by ${w.view.bucket.toLowerCase()}` : ''} · Esc closes`}>
          {w.kind === 'drill'
            ? <TrendView view={w.view} tableId={`drill-${w.view.level}`} displayFrom="trend" compactChart
                onDrill={openDrill(w.view)} onRows={openRows(w.view)} refreshTick={0} />
            : <RowsView view={w.view} which={w.which} />}
        </Modal>
      ))}
    </div>
  )
}
