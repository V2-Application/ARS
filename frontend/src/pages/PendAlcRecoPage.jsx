/**
 * PendAlcRecoPage — Full reconciliation view for ARS_PEND_ALC
 * Shows aging, open rows by MODE / SRC RDC / TYPE / SOURCE / MAJ_CAT (shared table: Display, Columns,
 * CSV, TOTAL), sessions, the Pending vs MSA gap and the filterable detail. Held-from-BDC
 * lines are on Pending Allocation › BDC Hold (gap report) since 2026-11-24.
 * Actions: Generate BDC opens Pending Allocation › Generate BDC (its own page since
 * 2026-11-23); trigger MSA patch.
 */
import { useState, useEffect, useCallback, useMemo, useRef } from 'react'
import { useSearchParams, useNavigate } from 'react-router-dom'
import { pendAlcAPI } from '@/services/api'
import ScopeNote from '@/components/rls/ScopeNote'
import useAuthStore from '@/store/authStore'
import { fmtDateTime, todayIst } from '@/utils/istTime'
import toast from 'react-hot-toast'
import { RefreshCw, BarChart2, Download, AlertTriangle, ChevronDown, ChevronRight, AlertOctagon, FileSpreadsheet, XCircle } from 'lucide-react'
import { promptDialog } from '@/components/ui/ConfirmDialog'
import { GhTable, Fig } from '@/components/reports/GhTable'
import { filterActive } from '@/components/facons/ColumnFilter'

const C = {
  primary: '#4f46e5', blue: '#0891b2', green: '#16a34a',
  amber: '#d97706', red: '#dc2626', text: '#1e293b',
  textSub: '#64748b', textMuted: '#94a3b8', border: '#e2e8f0',
  bg: '#f8fafc', card: '#ffffff',
}

const AGING_ACCENT = { '0-7d': C.green, '8-30d': C.blue, '31-60d': C.amber, '60d+': C.red }
// the detail table's sort until the user picks one (a cleared sort comes back to it)
const ROWS_SORT = { key: 'approved_at', dir: 'desc' }


function fmt(n) {
  return typeof n === 'number' ? n.toLocaleString(undefined, { maximumFractionDigits: 0 }) : '—'
}

// Tiles are one compact line of figures (2026-11-27, user: the page took too much space):
// label, then the big figure with its small note on the same line.
const tileLabel = { fontSize: 9, fontWeight: 700, letterSpacing: '.06em', marginBottom: 2,
                    paddingRight: 20, whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }
const tileFigs = { display: 'flex', alignItems: 'baseline', columnGap: 5, flexWrap: 'wrap' }

function AgingTile({ band, rows, pend_qty, alloc_qty, active, onClick, onExport, exporting }) {
  const accent = AGING_ACCENT[band] || C.textSub
  const pct = alloc_qty > 0 ? (100 * pend_qty / alloc_qty).toFixed(0) : '—'
  return (
    <div onClick={onClick} title={`Open pending approved ${band} ago · units still to ship · click to filter`}
      style={{ background: C.card, border: `1px solid ${active ? accent : C.border}`,
               borderRadius: 6, padding: '5px 9px',
               borderLeft: `3px solid ${accent}`,
               cursor: onClick ? 'pointer' : 'default',
               boxShadow: active ? `0 0 0 1px ${accent} inset` : 'none',
               position: 'relative', minWidth: 0 }}>
      <div style={{ ...tileLabel, color: accent }}>{band}{active && ' ●'}</div>
      <div style={tileFigs}>
        <span style={{ fontSize: 16, fontWeight: 800, color: C.text, lineHeight: 1.1 }}>{fmt(pend_qty)}</span>
        <span style={{ fontSize: 9, color: C.textMuted }}>{fmt(rows)} rows · {pct}% of alloc</span>
      </div>
      {onExport && (
        <button onClick={(e) => { e.stopPropagation(); onExport() }}
          disabled={exporting}
          title={`Export ${band} rows to Excel`}
          style={tileExportBtn(accent, exporting)}>
          <Download size={10}/>
        </button>
      )}
    </div>
  )
}

function StatusTile({ color, label, rows, qty, hint, note, active, onClick, onExport, exporting }) {
  return (
    <div onClick={onClick} title={hint || label}
      style={{ background: C.card, border: `1px solid ${active ? color : C.border}`,
               borderRadius: 6, padding: '5px 9px',
               borderLeft: `3px solid ${color}`,
               cursor: onClick ? 'pointer' : 'default',
               boxShadow: active ? `0 0 0 1px ${color} inset` : 'none',
               position: 'relative', minWidth: 0 }}>
      <div style={{ ...tileLabel, color }}>{label}{active && ' ●'}</div>
      <div style={tileFigs}>
        <span style={{ fontSize: 16, fontWeight: 800, color: C.text, lineHeight: 1.1 }}>{fmt(rows)}</span>
        <span style={{ fontSize: 9, color: C.textMuted }}>rows · {fmt(qty)} units</span>
      </div>
      {note && <div style={{ fontSize: 8, color: C.textMuted, marginTop: 1, whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>{note}</div>}
      {onExport && (
        <button onClick={(e) => { e.stopPropagation(); onExport() }}
          disabled={exporting}
          title={`Export ${label} rows to Excel`}
          style={tileExportBtn(color, exporting)}>
          <Download size={10}/>
        </button>
      )}
    </div>
  )
}

const tileExportBtn = (color, exporting) => ({
  position: 'absolute', top: 4, right: 4,
  background: '#fff', border: `1px solid ${color}40`,
  color, borderRadius: 3, padding: '2px 4px',
  cursor: exporting ? 'wait' : 'pointer',
  display: 'flex', alignItems: 'center',
  opacity: exporting ? 0.5 : 1,
})

function ModeBadge({ value }) {
  const color = value === 'MANUAL' ? C.amber : C.primary
  return (
    <span style={{ fontSize: 8, fontWeight: 700, padding: '2px 6px', borderRadius: 3,
                   background: color + '22', color }}>
      {value || 'AUTO'}
    </span>
  )
}

function TypeBadge({ value }) {
  const v = value || 'LEGACY'
  const color = v === 'GRT' ? C.amber : v === 'FRESH' ? C.green : (v === 'FA' || v === 'CONS') ? '#7c3aed' : C.textMuted
  return (
    <span style={{ fontSize: 8, fontWeight: 700, padding: '2px 6px', borderRadius: 3,
                   background: v === 'LEGACY' ? '#f1f5f9' : color + '22', color }}>
      {v}
    </span>
  )
}

// Spacing (2026-11-27, user: "taking too much space … utilize more space"): one gap everywhere,
// the narrowest summary card, and the height of the MAJ_CAT / SESSION pair.
const GAP = 8
const SUM_MIN = 360
const PAIR_H = '40vh'

// Shared-table settings for this page (layouts + Display saved per user on the server).
const PREFS = 'pendAlcReco.table.'
const PAGE = 'PAGE_PEND_RECO'
const SUM_KEYS = ['alloc_qty', 'bdc_qty', 'do_qty', 'pend_qty', 'pending_bdc_qty', 'rows']
const sumTotals = shown => Object.fromEntries(SUM_KEYS.map(k => [k, shown.reduce((t, r) => t + (r[k] || 0), 0)]))

// title + note on one line (a long note ends in … and shows in full on hover)
function SumCard({ title, sub, children }) {
  return (
    <div style={{ background: C.card, border: `1px solid ${C.border}`, borderRadius: 6, padding: '5px 4px 4px', minWidth: 0 }}>
      <div style={{ display: 'flex', alignItems: 'baseline', gap: 6, marginBottom: 3, padding: '0 2px', minWidth: 0 }}>
        <div style={{ fontSize: 10, fontWeight: 700, color: C.textSub, letterSpacing: '.05em', whiteSpace: 'nowrap' }}>{title}</div>
        {sub && <div title={sub} style={{ fontSize: 9, color: C.textMuted, whiteSpace: 'nowrap', overflow: 'hidden',
                                          textOverflow: 'ellipsis', minWidth: 0 }}>{sub}</div>}
      </div>
      {children}
    </div>
  )
}

// a FastAPI detail may be an object — always a string for the toast
const errText = (e, fallback) => {
  const d = e?.response?.data?.detail
  if (typeof d === 'string' && d.trim()) return d
  if (d && typeof d.detail === 'string') return d.detail
  return e?.message || fallback
}
const n0 = (v) => Math.round(Number(v) || 0).toLocaleString('en-IN')

// What an adhoc close will do, as a small table (the confirmation dialog's body)
function WillDoTable({ rows }) {
  const cell = { padding: '3px 6px', borderBottom: `1px solid ${C.border}`, fontSize: 10.5 }
  return (
    <table style={{ borderCollapse: 'collapse', width: '100%' }}>
      <thead><tr style={{ background: C.bg }}>
        {['', 'COUNT', 'NOTE'].map((h, i) => (
          <th key={i} style={{ ...cell, fontSize: 9, color: C.textSub, textAlign: i === 1 ? 'right' : 'left' }}>{h}</th>
        ))}
      </tr></thead>
      <tbody>
        {rows.map(([label, v, note]) => (
          <tr key={label}>
            <td style={{ ...cell, fontWeight: 600 }}>{label}</td>
            <td style={{ ...cell, textAlign: 'right', fontWeight: 700 }}>{n0(v)}</td>
            <td style={{ ...cell, color: C.textMuted }}>{note}</td>
          </tr>
        ))}
      </tbody>
    </table>
  )
}

function StatusBadge({ closed }) {
  return (
    <span style={{ fontSize: 8, fontWeight: 700, padding: '2px 6px', borderRadius: 3,
                   background: closed ? '#dcfce7' : '#fef3c7',
                   color: closed ? C.green : C.amber }}>
      {closed ? 'CLOSED' : 'OPEN'}
    </span>
  )
}

function BdcStatusBadge({ value }) {
  if (!value) return <span style={{color:C.textMuted}}>—</span>
  const map = {
    NEVER_SENT:     { bg:'#f1f5f9',  fg:C.textMuted, label:'NEVER SENT'    },
    OPEN:           { bg:'#fef3c7',  fg:C.amber,     label:'OPEN'          },
    PARTIAL:        { bg:'#dbeafe',  fg:C.blue,      label:'PARTIAL'       },
    CLOSED_PARTIAL: { bg:'#fde68a',  fg:'#b45309',   label:'CLOSED PARTIAL'},
    CONFIRMED:      { bg:'#dcfce7',  fg:C.green,     label:'CONFIRMED'     },
    CANCELLED:      { bg:'#fee2e2',  fg:C.red,       label:'CANCELLED'     },
  }
  const s = map[value] || { bg:'#f1f5f9', fg:C.textSub, label:value }
  return (
    <span style={{ fontSize:8, fontWeight:700, padding:'2px 6px', borderRadius:3,
                   background:s.bg, color:s.fg }}>
      {s.label}
    </span>
  )
}

// ── Session trend (user, 2026-11-30: "pending session wise trend report — how much alloc done that
// session and how much DO done date wise and adhoc close till session not complete") ─────────────
// One row per allocation session: allocated (as approved), DO and adhoc close in all and day by day
// with their TOTAL (DO + adhoc; user 2026-11-30: "instead of LEFT add total of DO and adhoc"),
// Open / Complete. Built on the server from the ledger (same event model as Pending Trend) —
// GET /pend-alc/session-trend.
const ST_MEAS = [
  ['do', 'DO', 'Pieces that went out on a DO that day (dated by the DO)'],
  ['adhoc', 'ADHOC', "Pieces adhoc-closed that day: a closed row's pending, and QTY cuts"],
  ['total', 'TOTAL', 'DO + adhoc close that day'],
]
const MON = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']
const dShort = (iso) => (iso ? `${+iso.slice(8, 10)} ${MON[+iso.slice(5, 7) - 1]}` : '')
// YYYY-MM-DD ± n days, on the calendar date itself (no time zone involved)
const addDays = (iso, n) => {
  const [y, m, d] = iso.split('-').map(Number)
  const t = new Date(y, m - 1, d + n)
  return `${t.getFullYear()}-${String(t.getMonth() + 1).padStart(2, '0')}-${String(t.getDate()).padStart(2, '0')}`
}
const ST_SUM = ['alloc_qty', 'do_qty', 'adhoc_qty', 'pend_qty', 'open_rows', 'rows']

function SessionTrendCard({ onSession, canExport }) {
  const [open, setOpen] = useState(true)
  const [to, setTo] = useState(() => todayIst())
  // opens on the last 7 days, Not complete, TOTAL under each day (user 2026-12-01); DO / ADHOC on a click
  const [from, setFrom] = useState(() => addDays(todayIst(), -6))
  const [show, setShow] = useState('open')                // all | open | complete
  const [meas, setMeas] = useState(['total'])             // the columns under each day
  const [st, setSt] = useState({ loading: false, data: null, error: null })
  const [elapsed, setElapsed] = useState(0)
  const req = useRef(0)
  const load = useCallback((refresh = false) => {
    if (!from || !to) return
    const id = ++req.current
    setSt(x => ({ loading: true, data: x.data, error: null }))
    setElapsed(0)
    const t0 = Date.now()
    const timer = setInterval(() => setElapsed(Math.round((Date.now() - t0) / 1000)), 1000)
    pendAlcAPI.sessionTrend({ date_from: from, date_to: to, ...(refresh ? { refresh: true } : {}) })
      .then(({ data }) => { if (req.current === id) setSt({ loading: false, data: data?.data || null, error: null }) })
      .catch(e => { if (req.current === id) setSt(x => ({ loading: false, data: x.data, error: errText(e, 'Session trend failed') })) })
      .finally(() => clearInterval(timer))
  }, [from, to])
  useEffect(() => {
    if (!open) return undefined
    const w = setTimeout(() => load(false), 350)          // let a date being typed settle
    return () => clearTimeout(w)
  }, [open, load])

  const d = st.data
  const days = useMemo(() => d?.days || [], [d])
  const counts = d?.counts || { sessions: 0, open: 0, complete: 0 }
  // one flat row per session: the day figures as their own keys, so sort / filter / CSV see them
  const rows = useMemo(() => (d?.rows || [])
    .filter(r => show === 'all' || (show === 'open' ? r.status === 'OPEN' : r.status === 'COMPLETE'))
    .map(r => {
      const o = { ...r, status_text: r.status === 'OPEN' ? 'Open' : 'Complete' }
      const put = (k, dq, aq) => { o[`do:${k}`] = dq; o[`adhoc:${k}`] = aq; o[`total:${k}`] = (dq || 0) + (aq || 0) }
      days.forEach((x, i) => put(x.d, r.do[i], r.adhoc[i]))
      put('before', r.before[1], r.before[2])
      put('after', r.after[1], r.after[2])
      return o
    }), [d, days, show])

  const pct = v => (v == null || v === '' ? '' : `${Number(v).toFixed(1)}%`)
  const dayCols = (k, band) => ST_MEAS.filter(([m]) => meas.includes(m)).map(([m, label, tip]) => ({
    key: `${m}:${k}`, label, tip, align: 'right', band, value: r => r[`${m}:${k}`] ?? '',
    render: r => {
      const v = r[`${m}:${k}`]
      if (!v) return ''                                    // nothing moved that day
      if (m === 'total') return <span style={{ fontWeight: 700, color: C.text }}><Fig v={v}/></span>
      return <span style={{ color: m === 'do' ? C.green : C.red }}><Fig v={v}/></span>
    },
  }))
  const bands = [
    ...(d?.has_before ? [{ key: 'before', label: `Before ${dShort(d.from)}`, tip: 'Movements before From (sessions still open)' }] : []),
    ...days.map(x => ({ key: `day:${x.d}`, label: `${x.label} · ${x.dow}`, tip: `${x.label} (IST day)` })),
    ...(d?.has_after ? [{ key: 'after', label: `After ${dShort(d.to)}`, tip: 'Movements after To' }] : []),
  ]
  const columns = [
    { key: 'session_id', label: 'SESSION', tip: "Click to show the session's rows in the detail table below",
      render: r => <button type="button" onClick={() => onSession(r.session_id, false)}
        style={{ background: 'none', border: 'none', padding: 0, cursor: 'pointer', color: C.primary, fontFamily: 'monospace', fontSize: 9 }}>{r.session_id}</button> },
    { key: 'source', label: 'SOURCE', render: r => <ModeBadge value={r.source}/> },
    { key: 'approved_at', label: 'APPROVED (IST)', value: r => r.approved_at || '',
      render: r => <span style={{ color: C.textMuted }}>{fmtDateTime(r.approved_at, { seconds: false })}</span> },
    { key: 'alloc_qty', label: 'ALLOC', align: 'right', tip: 'Allocated in the session as approved (adhoc QTY cuts counted back in)' },
    { key: 'do_qty', label: 'DO', align: 'right', tip: 'Pieces shipped on a DO so far',
      render: r => <span style={{ color: C.green }}><Fig v={r.do_qty}/></span> },
    { key: 'adhoc_qty', label: 'ADHOC CLOSE', align: 'right', tip: 'Pieces adhoc-closed so far (closed rows and QTY cuts)',
      render: r => <span style={{ color: r.adhoc_qty > 0 ? C.red : C.textMuted }}><Fig v={r.adhoc_qty}/></span> },
    { key: 'pend_qty', label: 'PENDING', align: 'right', tip: 'ALLOC − DO − ADHOC CLOSE: still to ship',
      render: r => <span style={{ fontWeight: 700, color: r.pend_qty > 0 ? C.amber : C.green }}><Fig v={r.pend_qty}/></span> },
    { key: 'done_pct', label: 'DONE %', align: 'right', tip: '(DO + adhoc close) ÷ allocated', value: r => r.done_pct ?? '',
      render: r => <span style={{ color: r.done_pct >= 100 ? C.green : C.text }}>{pct(r.done_pct)}</span> },
    { key: 'do_pct', label: 'DO %', align: 'right', tip: 'DO ÷ allocated', value: r => r.do_pct ?? '', render: r => pct(r.do_pct) },
    { key: 'open_rows', label: 'OPEN ROWS', align: 'right', tip: 'Ledger rows still open — click to show them in the detail table below',
      render: r => (r.open_rows > 0
        ? <button type="button" onClick={() => onSession(r.session_id, true)} title="Show these open rows in the detail table below"
            style={{ background: 'none', border: 'none', padding: 0, cursor: 'pointer', color: C.primary, textDecoration: 'underline dotted' }}><Fig v={r.open_rows}/></button>
        : <Fig v={0}/>) },
    { key: 'rows', label: 'ROWS', align: 'right', tip: 'Ledger rows in the session' },
    { key: 'status_text', label: 'STATUS', tip: 'Complete = no open row left (date of its last DO / adhoc close) · days = approval to complete, or to today',
      render: r => (r.status === 'OPEN'
        ? <span style={{ fontSize: 8, fontWeight: 700, padding: '2px 6px', borderRadius: 3, background: '#fef3c7', color: C.amber }}>OPEN · {r.days} d</span>
        : <span style={{ fontSize: 8, fontWeight: 700, padding: '2px 6px', borderRadius: 3, background: '#dcfce7', color: C.green }}>COMPLETE {dShort(r.complete_on)} · {r.days} d</span>) },
    { key: 'last_do_at', label: 'LAST DO (IST)', value: r => r.last_do_at || '',
      render: r => <span style={{ color: C.textMuted }}>{r.last_do_at ? fmtDateTime(r.last_do_at, { seconds: false }) : ''}</span> },
    ...(d?.has_before ? dayCols('before', 'before') : []),
    ...days.flatMap(x => dayCols(x.d, `day:${x.d}`)),
    ...(d?.has_after ? dayCols('after', 'after') : []),
  ]
  const totals = shown => {
    const t = Object.fromEntries(ST_SUM.map(k => [k, shown.reduce((n, r) => n + (r[k] || 0), 0)]))
    const keys = [...days.map(x => x.d), 'before', 'after']
    keys.forEach(k => ST_MEAS.forEach(([m]) => { t[`${m}:${k}`] = shown.reduce((n, r) => n + (r[`${m}:${k}`] || 0), 0) }))
    t.done_pct = t.alloc_qty > 0 ? pct(100 * (t.do_qty + t.adhoc_qty) / t.alloc_qty) : ''
    t.do_pct = t.alloc_qty > 0 ? pct(100 * t.do_qty / t.alloc_qty) : ''
    return t
  }
  const chip = (on) => ({ fontSize: 10, padding: '2px 8px', borderRadius: 10, cursor: 'pointer',
    border: `1px solid ${on ? C.primary : C.border}`, background: on ? '#eef2ff' : '#fff', color: on ? C.primary : C.textSub })
  const inp = { fontSize: 10, padding: '3px 6px', border: `1px solid ${C.border}`, borderRadius: 4, outline: 'none', background: '#fff' }
  const span = (n) => { setTo(todayIst()); setFrom(addDays(todayIst(), -(n - 1))) }
  const toggleMeas = (m) => setMeas(x => (x.includes(m)
    ? (x.length > 1 ? x.filter(y => y !== m) : x)                 // at least one stays
    : ST_MEAS.map(([k]) => k).filter(k => k === m || x.includes(k))))

  return (
    <div style={{ background: C.card, border: `1px solid ${C.border}`, borderRadius: 6, overflow: 'hidden', marginBottom: GAP }}>
      <div onClick={() => setOpen(v => !v)} role="button" tabIndex={0}
           onKeyDown={e => { if (e.key === 'Enter' || e.key === ' ') setOpen(v => !v) }}
           style={{ padding: '5px 8px', borderBottom: open ? `1px solid ${C.border}` : 'none', display: 'flex',
                    alignItems: 'center', justifyContent: 'space-between', cursor: 'pointer', userSelect: 'none', gap: 8 }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 6, minWidth: 0 }}>
          {open ? <ChevronDown size={12} color={C.textSub}/> : <ChevronRight size={12} color={C.textSub}/>}
          <div style={{ fontSize: 10, fontWeight: 700, color: C.textSub, letterSpacing: '.05em', whiteSpace: 'nowrap' }}>SESSION TREND</div>
          <div style={{ fontSize: 9, color: C.textMuted, whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>
            per session: allocated, then DO and adhoc close day by day (and their total), until the session is complete
          </div>
        </div>
        <div style={{ fontSize: 9, color: C.textMuted, whiteSpace: 'nowrap' }}>
          {st.loading ? `reading… ${elapsed}s` : d ? `${counts.sessions} sessions · ${counts.open} open · ${counts.complete} complete` : ''}
        </div>
      </div>
      {open && (
        <div style={{ padding: 6 }}>
          <div style={{ display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 6, marginBottom: 6 }}>
            <label style={{ fontSize: 9, color: C.textMuted }}>From</label>
            <input type="date" value={from} max={to} onChange={e => setFrom(e.target.value)} style={inp}/>
            <label style={{ fontSize: 9, color: C.textMuted }}>To</label>
            <input type="date" value={to} min={from} onChange={e => setTo(e.target.value)} style={inp}/>
            {[7, 14, 30].map(n => <button key={n} type="button" style={chip(false)} onClick={() => span(n)}>Last {n} days</button>)}
            <span style={{ width: 1, height: 16, background: C.border, margin: '0 2px' }}/>
            <span style={{ fontSize: 9, color: C.textMuted }}>Show</span>
            {[['all', `All (${counts.sessions})`], ['open', `Not complete (${counts.open})`], ['complete', `Complete (${counts.complete})`]].map(([v, l]) => (
              <button key={v} type="button" style={chip(show === v)} onClick={() => setShow(v)}>{l}</button>))}
            <span style={{ width: 1, height: 16, background: C.border, margin: '0 2px' }}/>
            <span style={{ fontSize: 9, color: C.textMuted }}>Each day</span>
            {ST_MEAS.map(([m, l, tip]) => (
              <button key={m} type="button" title={tip} style={chip(meas.includes(m))} onClick={() => toggleMeas(m)}>{l}</button>))}
            <div style={{ flex: 1 }}/>
            <button type="button" onClick={() => load(true)} disabled={st.loading}
              style={{ fontSize: 10, padding: '3px 10px', borderRadius: 4, border: `1px solid ${C.border}`, background: '#fff', color: C.textSub,
                       cursor: 'pointer', display: 'flex', alignItems: 'center', gap: 4 }}>
              <RefreshCw size={10} style={{ animation: st.loading ? 'spin 1s linear infinite' : 'none' }}/> Refresh
            </button>
          </div>
          {st.error && (
            <div style={{ fontSize: 10, color: C.red, background: '#fef2f2', border: '1px solid #fecaca', borderRadius: 4,
                          padding: '4px 10px', marginBottom: 6 }}>{st.error}</div>
          )}
          <div style={{ opacity: st.loading && d ? 0.6 : 1 }}>
            <GhTable id="session_trend" prefsPrefix={PREFS} exportPage={PAGE} slim compact stickyFirst
              rows={rows} columns={columns} bands={bands} rowKey={r => r.key} totals={totals} maxHeight="50vh"
              defaultSort={{ key: 'approved_at', dir: 'desc' }} defaultHidden={['rows', 'do_pct', 'last_do_at']}
              csvName={canExport ? `PEND_ALC_SESSION_TREND_${(d?.from || from).replace(/-/g, '')}_${(d?.to || to).replace(/-/g, '')}` : undefined}
              emptyText={st.loading ? 'Reading…' : 'No sessions approved in these days and none still open'}/>
          </div>
          <div style={{ fontSize: 9, color: C.textMuted, marginTop: 4 }}>
            Sessions approved From–To plus every session that still has open rows. ALLOC counts on the approval day, DO on its DO date,
            an adhoc close on the day it was closed; TOTAL = DO + adhoc close of the day (IST days).
          </div>
        </div>
      )}
    </div>
  )
}

export default function PendAlcRecoPage() {
  const can = useAuthStore(s => s.can)
  const canBdc = can('PAGE_PEND_BDC_GENERATE')     // Generate BDC page (VIEW)
  const navigate = useNavigate()
  const canExport = can('PAGE_PEND_RECO', 'EXPORT')
  const canAdhoc = can('PAGE_PEND_ADHOC_CLOSE', 'DELETE')     // close the gap straight away
  // Deep link: /pend-alc/reco?session=<SESSION_ID>[&source=<ALLOC_MODE>][&closed=open|closed|all]
  // pre-fills the filters below (the grid fetches on its own when they change).
  // A session link shows open AND closed rows unless `closed` says otherwise.
  // No query string → the page behaves exactly as before.
  const [searchParams] = useSearchParams()
  const qSession = (searchParams.get('session') || '').trim()
  const qSource  = (searchParams.get('source') || '').trim().toUpperCase()
  const qClosed  = searchParams.get('closed') || ''
  const [recoSummary, setRecoSummary] = useState(null)
  const [summaryLoading, setSummaryLoading] = useState(false)
  const [sessions, setSessions] = useState([])
  const [sessionsLoading, setSessionsLoading] = useState(false)
  // Open by default since 2026-11-27: it sits beside BY MAJ_CAT at the same height, so a long
  // session list no longer pushes the detail grid down (it was collapsed for that). Still foldable.
  const [sessionsCollapsed, setSessionsCollapsed] = useState(false)

  // Bump `gridBumpKey` to read the detail rows again (Apply, summary clicks).
  const [gridBumpKey, setGridBumpKey] = useState(0)

  // Filters
  const [fDateFrom, setFDateFrom] = useState('')
  const [fDateTo,   setFDateTo]   = useState('')
  const [fRdc,      setFRdc]      = useState('')
  const [fMajCat,   setFMajCat]   = useState('')
  const [fMode,     setFMode]     = useState(qSource)
  // Typed pend filter — '' | FRESH | GRT | FA | CONS | LEGACY (rows with no ALLOC_TYPE). FA / CONS = the FA & CONS lines (2026-11-30).
  const [fAllocType, setFAllocType] = useState('')
  // PEND_ALC.SOURCE — '' | AUTO | 1SZ | MANUAL | BIN2BIN (MODE is ALLOC_MODE: TBL / RL / TBC / 1SZ / MANUAL …).
  const [fSource,   setFSource]   = useState('')
  const gridRef = useRef(null)
  const [fClosed,   setFClosed]   = useState(() => (                // 'open' | 'closed' | 'all'
    ['open', 'closed', 'all'].includes(qClosed) ? qClosed : qSession ? 'all' : 'open'))
  const [fSession,  setFSession]  = useState(qSession)
  // Follow a new deep link while the page is already open (e.g. a second
  // "Open in Pend ALC" click). Only acts when the query string carries a value.
  useEffect(() => {
    if (!qSession) return
    setFSession(qSession)
    setFClosed(['open', 'closed', 'all'].includes(qClosed) ? qClosed : 'all')
  }, [qSession, qClosed])
  useEffect(() => { if (qSource) setFMode(qSource) }, [qSource])
  // Tile-driven filters — set by clicking a status / aging tile. Empty
  // strings mean "no tile filter active". The status filter accepts CSV
  // of BDC_HISTORY.STATUS values (incl. 'NEVER_SENT' for rows that never
  // had a BDC sent); aging accepts CSV of '0-7d' / '8-30d' / '31-60d' / '60d+'.
  const [fBdcStatus,  setFBdcStatus]  = useState('')
  const [fAgingBand,  setFAgingBand]  = useState('')
  const [exporting,   setExporting]   = useState('')   // tile id currently exporting

  // Pending vs MSA gap report — open pending whose MSA pool can't cover it.
  // Self-contained (no DataGrid) — small dataset since it's the actionable
  // subset of pending where ops should intervene (adhoc-close or wait for
  // the next MSA refresh).
  const [gapCollapsed, setGapCollapsed] = useState(false)
  const [gapData, setGapData]           = useState(null)
  const [gapLoading, setGapLoading]     = useState(false)
  const [gapPage, setGapPage]           = useState(1)
  const [gapPageSize]                   = useState(200)
  const [gapSortBy, setGapSortBy]       = useState('gap')
  const [gapSortDir, setGapSortDir]     = useState('desc')
  const [gapStatusFilter, setGapStatusFilter] = useState('') // '' | NO_MSA | SHORT
  const [gapExporting, setGapExporting] = useState(false)
  const [gapBusy, setGapBusy]           = useState('')    // '' | file | check | close



  const loadSummary = useCallback(async () => {
    setSummaryLoading(true)
    try {
      const { data } = await pendAlcAPI.recoSummary()
      setRecoSummary(data?.data || null)
    } catch {
      toast.error('Failed to load reco summary')
    } finally {
      setSummaryLoading(false)
    }
  }, [])

  const loadGap = useCallback(async () => {
    setGapLoading(true)
    try {
      const params = { page: gapPage, page_size: gapPageSize,
                       sort_by: gapSortBy, sort_dir: gapSortDir }
      if (fRdc)            params.rdc     = fRdc
      if (fMajCat)         params.maj_cat = fMajCat
      if (gapStatusFilter) params.status  = gapStatusFilter
      const { data } = await pendAlcAPI.pendVsMsaGap(params)
      setGapData(data?.data || null)
    } catch (e) {
      toast.error(e.response?.data?.detail || 'Failed to load gap report')
      setGapData(null)
    } finally {
      setGapLoading(false)
    }
  }, [fRdc, fMajCat, gapStatusFilter, gapPage, gapPageSize, gapSortBy, gapSortDir])

  const exportGap = async () => {
    setGapExporting(true)
    try {
      const params = {}
      if (fRdc)            params.rdc     = fRdc
      if (fMajCat)         params.maj_cat = fMajCat
      if (gapStatusFilter) params.status  = gapStatusFilter
      const { data: blob } = await pendAlcAPI.pendVsMsaGapExport(params)
      const url = URL.createObjectURL(blob)
      const a = document.createElement('a'); a.href = url
      const today = todayIst().replace(/-/g, '')
      a.download = `PEND_VS_MSA_GAP_${today}.csv`
      document.body.appendChild(a); a.click(); a.remove()
      setTimeout(() => URL.revokeObjectURL(url), 1000)
      toast.success('CSV downloaded')
    } catch (e) {
      toast.error(e.response?.data?.detail || 'Export failed')
    } finally {
      setGapExporting(false)
    }
  }

  // The gap → Adhoc Close (user, 2026-11-25). Same filters as the report: the status tile and
  // the page's SRC RDC / MAJ_CAT. NO MSA = the whole pending closes; SHORT = only the gap goes,
  // oldest pending first (Adhoc Close's own QTY order). FRESH pending only.
  const gapScope = () => {
    const p = {}
    if (fRdc.trim())    p.rdc     = fRdc.trim()
    if (fMajCat.trim()) p.maj_cat = fMajCat.trim()
    if (gapStatusFilter) p.status = gapStatusFilter
    return p
  }
  const gapWhat = gapStatusFilter === 'NO_MSA' ? 'NO MSA' : gapStatusFilter === 'SHORT' ? 'SHORT (MSA < PEND)' : 'NO MSA + SHORT'
  const downloadGapAdhoc = async () => {
    setGapBusy('file')
    try {
      const { data: blob } = await pendAlcAPI.pendVsMsaGapAdhocFile(gapScope())
      const url = URL.createObjectURL(blob)
      const a = document.createElement('a'); a.href = url
      a.download = `PEND_VS_MSA_ADHOC_CLOSE_${gapStatusFilter || 'ALL'}_${todayIst().replace(/-/g, '')}.xlsx`
      document.body.appendChild(a); a.click(); a.remove()
      setTimeout(() => URL.revokeObjectURL(url), 1000)
      toast.success('Adhoc Close file downloaded — upload it on Pending Allocation › Adhoc Close › Bulk upload')
    } catch (e) {
      toast.error(errText(e, 'Adhoc Close file failed'))
    } finally {
      setGapBusy('')
    }
  }
  const closeGap = async () => {
    const scope = gapScope()
    setGapBusy('check')
    let chk
    try {
      chk = (await pendAlcAPI.pendVsMsaGapClose({ ...scope, dry_run: true })).data
    } catch (e) {
      toast.error(errText(e, 'Check failed')); setGapBusy(''); return
    }
    setGapBusy('')
    if (!chk?.lines_total) { toast('Nothing to close: no FRESH pending above its MSA stock for these filters'); return }
    const g = chk.gap || {}
    const remarks = await promptDialog({
      tone: 'danger',
      title: 'Adhoc close the pending vs MSA gap?',
      subtitle: `${gapWhat} · SRC RDC ${scope.rdc || 'all'} · MAJ_CAT ${scope.maj_cat || 'all'} · FRESH pending only`,
      body: <WillDoTable rows={[
        ['Articles', g.keys, `${n0(g.no_msa_keys)} no MSA · ${n0(g.short_keys)} short`],
        ['Pending rows', chk.lines_total, `${n0(chk.pend_rows_closed)} close · ${n0(chk.pend_rows_cut)} cut`],
        ['Pieces cancelled', chk.qty_cancelled, `the gap: ${n0(g.gap_qty)} pcs`],
        ['Open BDC lines cancelled', chk.history_rows_cancelled, 'only where nothing stays pending'],
      ]}/>,
      bullets: [
        'NO MSA: the whole pending of the article closes.',
        'SHORT: only the gap goes, oldest pending first; the rest stays for the MSA stock.',
        ...(g.skipped_no_store ? [`${n0(g.skipped_no_store)} pending rows with no store are left out.`] : []),
      ],
      input: { label: 'Remarks', multiline: true, rows: 2,
               placeholder: 'Why these are closed — e.g. no MSA stock, closing before the next BDC',
               hint: 'Saved on every closed / cut row (REMARKS) and in the Operations Log' },
      confirmLabel: `Adhoc close ${n0(chk.lines_total)} rows`,
      footnote: 'Revertable from Pending Allocation › Operations Log',
    })
    if (remarks === null) return
    setGapBusy('close')
    try {
      const { data } = await pendAlcAPI.pendVsMsaGapClose({ ...scope, reason: remarks, dry_run: false })
      toast.success(`Cancelled ${n0(data.qty_cancelled)} pcs · ${n0(data.pend_rows_closed)} rows closed` +
        (data.pend_rows_cut ? ` · ${n0(data.pend_rows_cut)} cut` : '') +
        ` · ${n0(data.history_rows_cancelled)} BDC lines cancelled`)
      loadGap(); loadSummary(); setGridBumpKey(k => k + 1)
    } catch (e) {
      toast.error(errText(e, 'Adhoc close failed'))
    } finally {
      setGapBusy('')
    }
  }

  const toggleGapSort = (col) => {
    if (gapSortBy === col) setGapSortDir(d => d === 'asc' ? 'desc' : 'asc')
    else { setGapSortBy(col); setGapSortDir(col === 'rdc' || col === 'article_number' ? 'asc' : 'desc') }
    setGapPage(1)
  }


  const loadSessions = useCallback(async () => {
    setSessionsLoading(true)
    try {
      const { data } = await pendAlcAPI.sessions()
      setSessions(data?.data || [])
    } catch {
      // Silent — sessions panel is supplementary; the rest of the page
      // works fine without it.
    } finally {
      setSessionsLoading(false)
    }
  }, [])

  // The page-level filters (filter bar, tiles, summary clicks) — they pick the rows the detail
  // table, its CSV and the filtered export cover. The RDC box is the DISPATCH warehouse (src_rdc).
  const pageParams = useMemo(() => {
    const params = {}
    if (fDateFrom) params.date_from  = fDateFrom
    if (fDateTo)   params.date_to    = fDateTo
    if (fRdc)      params.src_rdc    = fRdc.trim()
    if (fMajCat)   params.maj_cat    = fMajCat.trim()
    if (fMode)     params.alloc_mode = fMode
    if (fAllocType) params.alloc_type = fAllocType
    if (fSource)   params.source     = fSource
    if (fSession)  params.session_id = fSession.trim()
    if (fClosed === 'open')   params.closed = false
    if (fClosed === 'closed') params.closed = true
    if (fBdcStatus) params.f_bdc_status = fBdcStatus
    if (fAgingBand) params.f_aging_band = fAgingBand
    return params
  }, [fDateFrom, fDateTo, fRdc, fMajCat, fMode, fAllocType, fSource, fClosed, fSession,
      fBdcStatus, fAgingBand])

  // The detail table — the shared table in server mode (Table Standard 10.1, as Pending Trend's
  // rows): its column filters, search and sort go to the server, which applies them to every row
  // the page filters pick and sends the first 5,000 in that order, with the count and totals of
  // all of them and each column's value list (cascading).
  const [colFilters, setColFilters] = useState({})
  const [rowSearch, setRowSearch]   = useState('')
  const [rowSort, setRowSortRaw]    = useState(ROWS_SORT)
  const setRowSort = useCallback((u) => setRowSortRaw(x => (typeof u === 'function' ? u(x) : u) || ROWS_SORT), [])
  const [rowsState, setRowsState]   = useState({ loading: true, data: null, error: null })
  const [rowsElapsed, setRowsElapsed] = useState(0)
  const rowsReq = useRef(0)
  // the table's own part of a request: its column filters, search and sort
  const tableParams = useMemo(() => {
    const on = Object.fromEntries(Object.entries(colFilters).filter(([, f]) => filterActive(f)))
    return {
      sort_key: rowSort.key, sort_dir: rowSort.dir,
      ...(Object.keys(on).length ? { cols: JSON.stringify(on) } : {}),
      ...(rowSearch.trim() ? { q: rowSearch.trim() } : {}),
    }
  }, [colFilters, rowSearch, rowSort])
  const rowsKey = JSON.stringify([pageParams, tableParams, gridBumpKey])
  useEffect(() => {
    const id = ++rowsReq.current
    setRowsState(x => ({ loading: true, data: x.data, error: null }))
    setRowsElapsed(0)
    let timer
    const wait = setTimeout(() => {      // let typing in a filter or the search box settle first
      const t0 = Date.now()
      timer = setInterval(() => setRowsElapsed(Math.round((Date.now() - t0) / 1000)), 1000)
      pendAlcAPI.recoRows({ ...pageParams, ...tableParams })
        .then(({ data }) => { if (rowsReq.current === id) setRowsState({ loading: false, data: data?.data, error: null }) })
        .catch(e => { if (rowsReq.current === id) setRowsState(x => ({ loading: false, data: x.data, error: e.response?.data?.detail || e.message || 'Rows failed' })) })
        .finally(() => clearInterval(timer))
    }, 450)
    return () => { clearTimeout(wait); clearInterval(timer) }
  }, [rowsKey])   // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => { loadSummary(); loadSessions() }, [loadSummary, loadSessions])
  // Gap report — refetches whenever the user toggles status, sort, page,
  // or the page-level RDC/MAJ_CAT filters. Skipped while the section is
  // collapsed so we don't hammer the DB unnecessarily.
  useEffect(() => { if (!gapCollapsed) loadGap() }, [loadGap, gapCollapsed])

  // Tile → filter mapping. Each tile sets `closed`, `f_bdc_status`,
  // `f_aging_band` to scope the detail grid + Excel export. Click the same
  // tile again to clear. Aging tiles + status tiles are independent — you
  // can stack one of each.
  //
  // Mapping rationale:
  //   pending_bdc  → closed=false AND latest BDC history STATUS is null /
  //                   terminal (NEVER_SENT/CLOSED_PARTIAL/CONFIRMED/CANCELLED).
  //                   Same set that the next /bdc-generate would pick up.
  //   pending_do   → closed=false AND latest BDC history STATUS = 'OPEN'.
  //   partial      → closed=false AND latest BDC history STATUS = 'CLOSED_PARTIAL'.
  //                   (Legacy 'PARTIAL' rows pre-cutover keep the same chip.)
  //   closed       → IS_CLOSED = 1.
  //   aging:<band> → aging band CSV filter + closed=false.
  const STATUS_TILE_MAP = {
    pending_bdc: { closed: 'open', bdc_status: 'NEVER_SENT,CLOSED_PARTIAL,CONFIRMED,CANCELLED' },
    pending_do:  { closed: 'open', bdc_status: 'OPEN' },
    partial:     { closed: 'open', bdc_status: 'CLOSED_PARTIAL,PARTIAL' },
    closed:      { closed: 'closed', bdc_status: '' },
  }

  const tileActive = useMemo(() => {
    const out = { pending_bdc: false, pending_do: false, partial: false, closed: false, aging: '' }
    for (const [k, v] of Object.entries(STATUS_TILE_MAP)) {
      if (fClosed === v.closed && fBdcStatus === v.bdc_status) out[k] = true
    }
    // If a status tile isn't matching but the user has *some* status
    // filter active, mark none — keeps the UI honest when filters drift.
    out.aging = fAgingBand || ''
    return out
  }, [fClosed, fBdcStatus, fAgingBand])

  const applyTileFilter = (tileId) => {
    const m = STATUS_TILE_MAP[tileId]
    if (!m) return
    // Toggle off if already active
    if (tileActive[tileId]) {
      setFClosed('open'); setFBdcStatus('')
      return
    }
    setFClosed(m.closed); setFBdcStatus(m.bdc_status)
    setGridBumpKey(k => k + 1)
  }

  const applyAgingFilter = (band) => {
    if (fAgingBand === band) { setFAgingBand(''); return }   // toggle off
    setFAgingBand(band)
    setGridBumpKey(k => k + 1)
  }

  // Export the detail rows to CSV — exactly what the detail table shows (every row, not only the
  // first 5,000): top-bar fields, any tile filter and the table's column filters, search and sort.
  const exportFiltered = async () => {
    setExporting('filtered')
    try {
      // what the detail table shows: page filters + its column filters, search and sort (every row)
      const { data: blob } = await pendAlcAPI.recoExport({ ...pageParams, ...tableParams })
      const url = URL.createObjectURL(blob)
      const a = document.createElement('a'); a.href = url
      const today = todayIst().replace(/-/g, '')
      a.download = `PEND_ALC_RECO_FILTERED_${today}.csv`
      document.body.appendChild(a); a.click(); a.remove()
      setTimeout(() => URL.revokeObjectURL(url), 1000)
      toast.success('CSV downloaded')
    } catch (e) {
      toast.error(e.response?.data?.detail || 'Export failed')
    } finally {
      setExporting('')
    }
  }

  // Per-tile CSV export — hits /reco-export with that tile's scope.
  const exportTile = async (tileId) => {
    const isAging = tileId.startsWith('aging:')
    const m = isAging
      ? { closed: 'open', bdc_status: '' }
      : STATUS_TILE_MAP[tileId]
    if (!m) return
    setExporting(tileId)
    try {
      const params = {}
      if (fDateFrom) params.date_from  = fDateFrom
      if (fDateTo)   params.date_to    = fDateTo
      if (fRdc)      params.src_rdc    = fRdc
      if (fMajCat)   params.maj_cat    = fMajCat
      if (fMode)     params.alloc_mode = fMode
      if (fAllocType) params.alloc_type = fAllocType
      if (fSource)   params.source     = fSource
      if (fSession)  params.session_id = fSession
      if (m.closed === 'open')   params.closed = false
      if (m.closed === 'closed') params.closed = true
      if (m.bdc_status) params.f_bdc_status = m.bdc_status
      if (isAging) params.f_aging_band = tileId.slice('aging:'.length)
      const { data: blob } = await pendAlcAPI.recoExport(params)
      const url = URL.createObjectURL(blob)
      const a = document.createElement('a'); a.href = url
      const today = todayIst().replace(/-/g, '')
      a.download = `PEND_ALC_RECO_${tileId.replace(':','_').toUpperCase()}_${today}.csv`
      document.body.appendChild(a); a.click(); a.remove()
      setTimeout(() => URL.revokeObjectURL(url), 1000)
      toast.success('CSV downloaded')
    } catch (e) {
      toast.error(e.response?.data?.detail || 'Export failed')
    } finally {
      setExporting('')
    }
  }

  // Generate BDC lives on its own page (FRESH / GRT, store list, any date);
  // the page's SRC RDC / MAJ_CAT filters go along.
  const openGenerateBdc = () => {
    const q = new URLSearchParams()
    if (fRdc) q.set('src_rdc', fRdc)
    if (fMajCat) q.set('maj_cat', fMajCat)
    navigate(`/pend-alc/generate-bdc${q.toString() ? '?' + q.toString() : ''}`)
  }

  const _btn = (variant = 'default') => {
    if (variant === 'primary') return {
      fontSize: 10, fontWeight: 700, padding: '5px 14px', borderRadius: 4,
      border: 'none', background: C.primary, color: '#fff', cursor: 'pointer',
      display: 'flex', alignItems: 'center', gap: 5,
    }
    if (variant === 'danger') return {
      fontSize: 10, fontWeight: 700, padding: '5px 14px', borderRadius: 4,
      border: 'none', background: C.red, color: '#fff', cursor: 'pointer',
      display: 'flex', alignItems: 'center', gap: 5,
    }
    if (variant === 'amber') return {
      fontSize: 10, fontWeight: 700, padding: '5px 14px', borderRadius: 4,
      border: `1px solid ${C.amber}`, background: C.amber + '10', color: C.amber,
      cursor: 'pointer', display: 'flex', alignItems: 'center', gap: 5,
    }
    return {
      fontSize: 10, padding: '4px 10px', borderRadius: 4,
      border: `1px solid ${C.border}`, background: '#fff', color: C.textSub,
      cursor: 'pointer', display: 'flex', alignItems: 'center', gap: 4,
    }
  }

  const inp = {
    fontSize: 10, padding: '4px 8px', border: `1px solid ${C.border}`,
    borderRadius: 4, outline: 'none', background: '#fff',
  }

  const s = recoSummary

  // Summary tables → the detail grid. The key (MODE / SRC RDC / TYPE / SOURCE) toggles that
  // page filter; ROWS (a count, Table Standard 7.7) sets it and brings the grid into view.
  const DIMS = {
    mode:   { get: fMode,      set: setFMode },
    src:    { get: fRdc,       set: setFRdc },
    type:   { get: fAllocType, set: setFAllocType },
    source: { get: fSource,    set: setFSource },
    majcat: { get: fMajCat,    set: setFMajCat },
  }
  const isOn = (dim, v) => (DIMS[dim].get || '').trim().toUpperCase() === String(v || '').toUpperCase()
  const toGrid = () => setTimeout(() => gridRef.current?.scrollIntoView({ behavior: 'smooth', block: 'start' }), 50)
  // open (a ROWS count): exactly the rows the count counts — every other filter goes, so the
  // grid's total = the count (the summary is over all open rows). A key click adds to the filters.
  const pick = (dim, v, open) => {
    if (!open && isOn(dim, v)) { DIMS[dim].set(''); return }
    if (open) {
      Object.entries(DIMS).forEach(([d, x]) => { if (d !== dim) x.set('') })
      setFDateFrom(''); setFDateTo(''); setFSession(''); setFBdcStatus(''); setFAgingBand('')
      setColFilters({}); setRowSearch('')
    }
    DIMS[dim].set(v); setFClosed('open'); setGridBumpKey(k => k + 1)
    if (open) toGrid()
  }
  const keyLink = (dim, v, node) => (
    <button type="button" onClick={() => pick(dim, v)}
      title={isOn(dim, v) ? 'Filter on — click to clear it' : 'Show only these rows in the detail table below'}
      style={{ background: 'none', border: 'none', padding: 0, cursor: 'pointer',
               outline: isOn(dim, v) ? `2px solid ${C.primary}` : 'none', outlineOffset: 1, borderRadius: 3 }}>
      {node}
    </button>
  )
  const PEND_BDC_TIP = 'Units waiting to be sent to SAP — what the next Generate BDC will pick up'
  const sumCols = (dim, key, label, tip, badge) => [
    { key, label, tip, render: r => (r[key]   // a blank key (e.g. no MAJ_CAT) cannot be filtered on
      ? keyLink(dim, r[key], badge ? badge(r[key]) : <b>{r[key]}</b>)
      : <span style={{ color: C.textMuted }}>(blank)</span>) },
    { key: 'alloc_qty', label: 'ALLOC', align: 'right', tip: 'Units approved on the open rows' },
    { key: 'bdc_qty', label: 'BDC', align: 'right', tip: "Units in an open BDC — sent to SAP, no DO yet (adds up to the open BDCs' total; a line SAP cancelled or that got its DO no longer counts)",
      render: r => <span style={{ color: C.blue }}><Fig v={r.bdc_qty}/></span> },
    { key: 'do_qty', label: 'DO', align: 'right', tip: 'Units SAP has made a DO for',
      render: r => <span style={{ color: C.green }}><Fig v={r.do_qty}/></span> },
    { key: 'pend_qty', label: 'PEND', align: 'right', tip: 'ALLOC − DO: still to ship',
      render: r => <span style={{ fontWeight: 700, color: r.pend_qty > 0 ? C.amber : C.green }}><Fig v={r.pend_qty}/></span> },
    { key: 'pending_bdc_qty', label: 'PEND BDC', align: 'right', tip: PEND_BDC_TIP,
      render: r => <span style={{ color: r.pending_bdc_qty > 0 ? C.red : C.textMuted, fontWeight: r.pending_bdc_qty > 0 ? 600 : 400 }}><Fig v={r.pending_bdc_qty}/></span> },
    { key: 'rows', label: 'ROWS', align: 'right', tip: 'Open rows — click to show them in the detail table below',
      render: r => (r.rows > 0 && r[key]
        ? <button type="button" onClick={() => pick(dim, r[key], true)} title="Show these rows in the detail table below"
            style={{ background: 'none', border: 'none', padding: 0, cursor: 'pointer', color: C.primary, textDecoration: 'underline dotted' }}>
            <Fig v={r.rows}/></button>
        : <Fig v={r.rows}/>) },
  ]
  const SUMMARIES = [
    { id: 'by_mode', dim: 'mode', key: 'mode', title: 'BY MODE', sub: 'open rows · ALLOC_MODE',
      cols: sumCols('mode', 'mode', 'MODE', 'How the units were allocated (ALLOC_MODE): TBL / RL / TBC = allocation run, 1SZ, MANUAL = Manual Entry', v => <ModeBadge value={v}/>) },
    { id: 'by_src', dim: 'src', key: 'rdc', title: 'BY SRC RDC', sub: 'dispatch warehouse · open rows',
      cols: sumCols('src', 'rdc', 'SRC RDC', 'Dispatch warehouse — one BDC file each') },
    { id: 'by_type', dim: 'type', key: 'type', title: 'BY TYPE', sub: 'FRESH / GRT / FA / CONS · LEGACY = no type (goes in the FRESH BDC)',
      cols: sumCols('type', 'type', 'TYPE', 'ALLOC_TYPE: FRESH, GRT, FA or CONS — Generate BDC makes a separate file for each; FA / CONS = the FA & CONS module\'s lines; LEGACY = no type, sent with FRESH', v => <TypeBadge value={v}/>) },
    { id: 'by_source', dim: 'source', key: 'source', title: 'BY SOURCE', sub: 'where the rows came from · AUTO / 1SZ / MANUAL / BIN2BIN',
      cols: sumCols('source', 'source', 'SOURCE', 'PEND_ALC.SOURCE: AUTO = approved allocation run, 1SZ, MANUAL = Manual Entry upload, BIN2BIN', v => <ModeBadge value={v}/>) },
  ]
  const majCols = sumCols('majcat', 'maj_cat', 'MAJ_CAT', 'Major category — click to show only its rows in the detail table below')
  // Drop-down choices: the values in the data plus the usual ones.
  const modeChoices = [...new Set(['TBL', 'RL', 'TBC', 'NL', '1SZ', 'MANUAL', 'BIN2BIN', ...(s?.by_mode || []).map(r => r.mode), fMode].filter(Boolean))]
  const sourceChoices = [...new Set(['AUTO', '1SZ', 'MANUAL', 'BIN2BIN', ...(s?.by_source || []).map(r => r.source), fSource].filter(Boolean))]

  // The detail table's columns. Figures go through <Fig> so Display › Numbers applies.
  const rowsData = rowsState.data
  const muted = <span style={{ color: C.textMuted }}>—</span>
  const detailCols = [
    { key: 'src_rdc', label: 'SRC RDC', tip: 'Dispatch warehouse — ships the qty',
      render: r => <span style={{ fontWeight: 600 }}>{r.src_rdc}</span> },
    { key: 'rdc', label: 'STORE RDC', tip: "The store's own warehouse",
      render: r => <span style={{ fontWeight: 600 }}>{r.rdc}</span> },
    { key: 'st_cd', label: 'ST_CD' },
    { key: 'article_number', label: 'ARTICLE',
      render: r => <span style={{ fontFamily: 'monospace', fontSize: 9 }}>{r.article_number}</span> },
    { key: 'gen_art_number', label: 'GEN_ART' },
    { key: 'maj_cat', label: 'MAJ_CAT' },
    { key: 'clr', label: 'CLR' },
    { key: 'alloc_mode', label: 'MODE', tip: 'ALLOC_MODE — TBL / RL / TBC = allocation run, 1SZ, MANUAL = Manual Entry',
      render: r => <ModeBadge value={r.alloc_mode}/> },
    { key: 'source', label: 'SOURCE', tip: 'Where the row came from: AUTO / 1SZ / MANUAL / BIN2BIN',
      render: r => <ModeBadge value={r.source}/> },
    { key: 'alloc_type', label: 'TYPE', tip: 'FRESH / GRT / FA / CONS · FA / CONS = the FA & CONS module\'s lines · LEGACY = no type (goes in the FRESH BDC)',
      render: r => <TypeBadge value={r.alloc_type}/> },
    { key: 'alloc_qty', label: 'ALLOC', align: 'right' },
    { key: 'bdc_qty', label: 'BDC', align: 'right', tip: "Units put in this row's last BDC — kept after that BDC line is DO'd, cancelled or closed (see BDC STATUS)",
      render: r => <span style={{ color: C.blue }}><Fig v={r.bdc_qty}/></span> },
    { key: 'bdc_unconfirmed', label: 'BDC UNCONF', align: 'right', tip: "In an open BDC, no DO yet — 0 once its BDC line is DO'd, cancelled (SAP / adhoc / hand close) or closed short",
      render: r => (r.bdc_unconfirmed > 0
        ? <span style={{ display: 'inline-flex', alignItems: 'center', gap: 3, color: C.amber }}>
            <AlertTriangle size={9}/><Fig v={r.bdc_unconfirmed}/></span>
        : muted) },
    { key: 'do_qty', label: 'DO', align: 'right',
      render: r => <span style={{ color: C.green }}><Fig v={r.do_qty}/></span> },
    { key: 'pend_qty', label: 'PEND', align: 'right', tip: 'ALLOC − DO: still to ship',
      render: r => <span style={{ fontWeight: 700, color: r.pend_qty > 0 ? C.amber : C.green }}><Fig v={r.pend_qty}/></span> },
    { key: 'bdc_alloc_no', label: 'BDC ALLOC #', tip: 'Allocation number of the latest BDC of this row',
      render: r => (r.bdc_alloc_no
        ? <span style={{ fontFamily: 'monospace', fontSize: 9, color: C.primary }}>{r.bdc_alloc_no}</span> : muted) },
    { key: 'bdc_status', label: 'BDC STATUS', tip: 'Status of the latest BDC · NEVER SENT = no BDC yet',
      render: r => <BdcStatusBadge value={r.bdc_status}/> },
    { key: 'do_received', label: 'DO RECVD', align: 'right',
      render: r => (r.do_received != null ? <span style={{ color: C.green }}><Fig v={r.do_received}/></span> : muted) },
    { key: 'aging_band', label: 'AGING', tip: 'Days since approved (sorts by the days)',
      render: r => {
        const accent = AGING_ACCENT[r.aging_band] || C.textSub
        return <span style={{ fontSize: 8, fontWeight: 700, padding: '2px 5px', borderRadius: 3,
                              background: accent + '22', color: accent }}>{r.aging_band} ({r.aging_days}d)</span>
      } },
    { key: 'do_number', label: 'DO NUMBER',
      render: r => (r.do_number ? <span style={{ fontFamily: 'monospace', fontSize: 9, color: C.textSub }}>{r.do_number}</span> : muted) },
    { key: 'approved_at', label: 'APPROVED (IST)', nofilter: true, tip: 'When the row was approved (sorts over every row)',
      value: r => r.approved_at || '',
      render: r => <span style={{ fontSize: 9, color: C.textMuted }}>{fmtDateTime(r.approved_at, { seconds: false })}</span> },
    { key: 'status', label: 'STATUS', render: r => <StatusBadge closed={r.is_closed}/> },
    { key: 'session_id', label: 'SESSION' },
    { key: 'remarks', label: 'REMARKS' },
  ]
  // the TOTAL row: every row that passes, not only the ones sent
  const rowTotals = useCallback(() => rowsData?.totals || {}, [rowsData])
  const rowValuesOf = useCallback((k) => {
    const v = rowsData?.values?.[k]
    if (!v) return null
    return {
      values: v.values, counts: v.counts,
      note: v.capped
        ? `The ${v.values.length.toLocaleString('en-IN')} values with the most rows, of ${v.total.toLocaleString('en-IN')} — type in the box to filter every row`
        : `Row counts over every row, not only the ${(rowsData.rows?.length || 0).toLocaleString('en-IN')} shown`,
    }
  }, [rowsData])
  const rowServer = useMemo(() => ({ total: rowsData?.rows_total ?? 0, valuesOf: rowValuesOf }), [rowsData, rowValuesOf])

  const sessionCols = [
    { key: 'session_id', label: 'SESSION_ID', tip: 'Click to show this session\'s rows in the detail table below',
      render: r => <button type="button" onClick={() => { setFSession(r.session_id); setGridBumpKey(k => k + 1); toGrid() }}
        style={{ background: 'none', border: 'none', padding: 0, cursor: 'pointer', color: C.primary, fontFamily: 'monospace', fontSize: 9 }}>{r.session_id}</button> },
    { key: 'approved_at', label: 'APPROVED (IST)', value: r => r.approved_at || '',
      render: r => <span style={{ color: C.textMuted }}>{fmtDateTime(r.approved_at, { seconds: false })}</span> },
    { key: 'source', label: 'SOURCE', render: r => <ModeBadge value={r.source}/> },
    { key: 'article_count', label: 'ARTICLES', align: 'right', tip: 'Articles in the session — click to show its rows below',
      render: r => (r.article_count > 0
        ? <button type="button" onClick={() => { setFSession(r.session_id); setGridBumpKey(k => k + 1); toGrid() }}
            style={{ background: 'none', border: 'none', padding: 0, cursor: 'pointer', color: C.primary, textDecoration: 'underline dotted' }}><Fig v={r.article_count}/></button>
        : <Fig v={0}/>) },
    { key: 'alloc_qty', label: 'ALLOC', align: 'right' },
    { key: 'bdc_qty', label: 'BDC', align: 'right', tip: "Units of the session in an open BDC — sent to SAP, no DO yet (a line SAP cancelled or that got its DO no longer counts)",
      render: r => <span style={{ color: C.blue }}><Fig v={r.bdc_qty}/></span> },
    { key: 'bdc_in_flight_qty', label: 'BDC IN FLIGHT', align: 'right',
      tip: 'Open BDC qty of this session — split evenly when the same (RDC, ST_CD, ARTICLE) is in more than one open session',
      render: r => <span style={{ color: r.bdc_in_flight_qty > 0 ? C.amber : C.textMuted, fontWeight: r.bdc_in_flight_qty > 0 ? 600 : 400 }}><Fig v={r.bdc_in_flight_qty}/></span> },
    { key: 'do_qty', label: 'DO', align: 'right', render: r => <span style={{ color: C.green }}><Fig v={r.do_qty}/></span> },
    { key: 'pend_qty', label: 'PEND', align: 'right',
      render: r => <span style={{ fontWeight: 700, color: r.pend_qty > 0 ? C.amber : C.green }}><Fig v={r.pend_qty}/></span> },
  ]

  return (
    <div style={{ padding: '10px 14px', fontFamily: 'Inter,system-ui,sans-serif',
                  fontSize: 11, color: C.text, background: C.bg, minHeight: '100vh' }}>

      {/* Header */}
      <div style={{ display: 'flex', alignItems: 'center', gap: 10, marginBottom: GAP }}>
        <BarChart2 size={15} color={C.primary}/>
        <div style={{ fontSize: 13, fontWeight: 800, color: C.text, whiteSpace: 'nowrap' }}>Pending Allocation Reconciliation <ScopeNote className="ml-2" /></div>
        <div style={{ fontSize: 10, color: C.textMuted, marginLeft: 4, whiteSpace: 'nowrap', overflow: 'hidden',
                      textOverflow: 'ellipsis', minWidth: 0 }}
          title="SRC_RDC = dispatch warehouse · RDC = store's own warehouse · ST_CD = destination store · Aging · BDC tracking · MSA sync">
          SRC_RDC = dispatch warehouse · RDC = store's own warehouse · ST_CD = destination store · Aging · BDC tracking · MSA sync
        </div>
        <div style={{ flex: 1 }}/>
        <button style={_btn()}
          onClick={() => { loadSummary(); loadSessions(); loadGap(); setGridBumpKey(k => k + 1) }}
          disabled={summaryLoading}>
          <RefreshCw size={11}
            style={{ animation: summaryLoading ? 'spin 1s linear infinite' : 'none' }}/>
          Refresh
        </button>
        {canBdc && (
          <button style={_btn('primary')} onClick={openGenerateBdc}
            title="Open Pending Allocation › Generate BDC (FRESH or GRT, store list, any date)">
            <Download size={11}/>
            Generate BDC
          </button>
        )}
      </div>

      {/* Status tiles — sit along the user's mental workflow:
            Approved, not in BDC     → ready for next /bdc-generate
            In flight (BDC awaiting DO) → BDC sent, DO not yet received
            Closed (shipped)          → DO ≥ ALLOC
          Both "open" tiles are anchored on PEND_ALC (not BDC_HISTORY) so
          aging total = Approved-not-in-BDC + In flight is an invariant.
          Each tile is clickable to filter the detail grid + has a small
          Download icon for per-tile CSV export.
          Status tiles and aging tiles share one row (2026-11-27); a narrow screen puts the
          aging tiles on a second row. */}
      <div style={{ display: 'flex', flexWrap: 'wrap', gap: GAP, marginBottom: GAP }}>
      <div style={{ flex: '3 1 420px', display: 'grid', gridTemplateColumns: 'repeat(3,minmax(0,1fr))', gap: 6 }}>
        {summaryLoading ? (
          <div style={{ gridColumn: '1/-1', padding: 10, textAlign: 'center',
                        color: C.textMuted, fontSize: 11 }}>Loading…</div>
        ) : (
          <>
            <StatusTile color={C.red}    label="Approved, not in BDC"
              hint={'Click to filter · approved units with no open BDC yet — what the next Generate BDC will stamp'
                + (s?.by_status?.resend_after_bdc?.rows
                  ? ` · ${fmt(s.by_status.resend_after_bdc.rows)} rows / ${fmt(s.by_status.resend_after_bdc.qty)} units of it were in a BDC whose line SAP cancelled, was closed or got a short DO — they go again with the store's next BDC`
                  : '')}
              note={s?.by_status?.resend_after_bdc?.rows
                ? `incl. ${fmt(s.by_status.resend_after_bdc.qty)} u to re-send (BDC line cancelled / short)` : undefined}
              {...(s?.by_status?.pending_bdc_generate
                  || s?.by_status?.awaiting_bdc
                  || { rows: 0, qty: 0 })}
              active={tileActive.pending_bdc}
              onClick={() => applyTileFilter('pending_bdc')}
              exporting={exporting === 'pending_bdc'}
              onExport={canExport ? () => exportTile('pending_bdc') : undefined}/>
            <StatusTile color={C.amber}  label="In flight (BDC awaiting DO)"
              hint="Click to filter · in an open BDC: sent to SAP, no DO yet — adds up to the open BDCs' total"
              {...(s?.by_status?.pending_do_against_bdc
                  || s?.by_status?.awaiting_do
                  || { rows: 0, qty: 0 })}
              active={tileActive.pending_do}
              onClick={() => applyTileFilter('pending_do')}
              exporting={exporting === 'pending_do'}
              onExport={canExport ? () => exportTile('pending_do') : undefined}/>
            <StatusTile color={C.green}  label="Closed (shipped)"
              hint="Click to filter · DO ≥ ALLOC — fully covered"
              {...(s?.by_status?.closed       || { rows: 0, qty: 0 })}
              active={tileActive.closed}
              onClick={() => applyTileFilter('closed')}
              exporting={exporting === 'closed'}
              onExport={canExport ? () => exportTile('closed') : undefined}/>
          </>
        )}
      </div>

      {/* Aging tiles — clickable filters + per-tile export */}
      <div style={{ flex: '4 1 560px', display: 'grid', gridTemplateColumns: 'repeat(4,minmax(0,1fr))', gap: 6 }}>
        {summaryLoading ? (
          <div style={{ gridColumn: '1/-1', padding: 10, textAlign: 'center', color: C.textMuted }}>
            Loading…
          </div>
        ) : (s?.by_aging || []).length ? (
          ['0-7d','8-30d','31-60d','60d+'].map(band => {
            const b = s.by_aging.find(x => x.aging_band === band) || { rows: 0, pend_qty: 0, alloc_qty: 0 }
            return <AgingTile key={band} band={band} {...b}
              active={tileActive.aging === band}
              onClick={() => applyAgingFilter(band)}
              exporting={exporting === 'aging:' + band}
              onExport={canExport ? () => exportTile('aging:' + band) : undefined}/>
          })
        ) : (
          <div style={{ gridColumn: '1/-1', padding: 10, textAlign: 'center', color: C.textMuted }}>
            No open pending rows.
          </div>
        )}
      </div>
      </div>

      {/* Open rows by MODE / SRC RDC / TYPE / SOURCE — the shared table (Table ▾: Display,
          Columns, Autofit, Full screen, CSV) with a TOTAL row. Key = filter the detail grid. */}
      {/* Side by side (2026-11-27, was one a row at 820 px): each table is a handful of rows and
          seven columns, Fit to screen + short figures unless the user's Display says otherwise.
          Two pairs: four a row on a wide page (≥ ~1,470 px), two by two on a laptop, one a row on a
          phone — never three and a lone one. A figure that still does not fit scrolls sideways in
          its card, never cut (GhTable). */}
      <div style={{ display: 'grid', gridTemplateColumns: `repeat(auto-fit,minmax(min(100%,${2 * SUM_MIN + GAP}px),1fr))`, gap: GAP, marginBottom: GAP }}>
        {[SUMMARIES.slice(0, 2), SUMMARIES.slice(2)].map((pair, i) => (
          <div key={i} style={{ display: 'grid', gridTemplateColumns: `repeat(auto-fit,minmax(min(100%,${SUM_MIN}px),1fr))`, gap: GAP, minWidth: 0 }}>
            {pair.map(t => (
              <SumCard key={t.id} title={t.title} sub={t.sub}>
                <GhTable id={t.id} prefsPrefix={PREFS} exportPage={PAGE} slim fit compact csvName={`PEND_ALC_open_${t.id}`}
                  rows={summaryLoading ? [] : (s?.[t.id === 'by_src' ? 'by_rdc' : t.id] || [])}
                  columns={t.cols} rowKey={r => r[t.key]} maxHeight="30vh" totals={sumTotals}
                  defaultSort={{ key: 'pend_qty', dir: 'desc' }}
                  rowClass={r => (isOn(t.dim, r[t.key]) ? 'bg-indigo-50' : '')}
                  emptyText={summaryLoading ? 'Loading…' : 'No open rows'}/>
              </SumCard>
            ))}
          </div>
        ))}
      </div>
      {/* By MAJ_CAT (moved here from Pending Allocation › Overview, 2026-11-24) and BY SESSION
          side by side at the same height (2026-11-27); one under the other on a narrow screen. */}
      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit,minmax(min(100%,560px),1fr))',
                    gap: GAP, marginBottom: GAP, alignItems: 'start' }}>
      <div style={{ minWidth: 0 }}>
        <SumCard title="BY MAJ_CAT" sub="open rows · click a MAJ_CAT to show its rows below">
          <GhTable id="by_majcat" prefsPrefix={PREFS} exportPage={PAGE} slim fit compact csvName="PEND_ALC_open_by_majcat"
            rows={summaryLoading ? [] : (s?.by_majcat || [])}
            columns={majCols} rowKey={r => r.maj_cat || '(blank)'} maxHeight={PAIR_H} totals={sumTotals}
            defaultSort={{ key: 'pend_qty', dir: 'desc' }}
            rowClass={r => (r.maj_cat && isOn('majcat', r.maj_cat) ? 'bg-indigo-50' : '')}
            emptyText={summaryLoading ? 'Loading…' : 'No open rows'}/>
        </SumCard>
      </div>

      {/* BY SESSION — open allocation sessions with BDC / DO / pending split.
          Lets ops see "how much pending from which session" at a glance and
          click through to filter the detail grid. Collapsible — click the
          header (or the chevron) to expand. */}
      <div style={{ background: C.card, border: `1px solid ${C.border}`,
                    borderRadius: 6, overflow: 'hidden', minWidth: 0 }}>
        <div onClick={() => setSessionsCollapsed(v => !v)}
             role="button" tabIndex={0}
             onKeyDown={e => { if (e.key === 'Enter' || e.key === ' ') setSessionsCollapsed(v => !v) }}
             style={{ padding: '5px 8px',
                      borderBottom: sessionsCollapsed ? 'none' : `1px solid ${C.border}`,
                      display: 'flex', alignItems: 'center', justifyContent: 'space-between',
                      cursor: 'pointer', userSelect: 'none' }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
            {sessionsCollapsed
              ? <ChevronRight size={12} color={C.textSub}/>
              : <ChevronDown  size={12} color={C.textSub}/>}
            <div style={{ fontSize: 10, fontWeight: 700, color: C.textSub, letterSpacing: '.05em' }}>
              BY SESSION (open rows)
            </div>
          </div>
          <div style={{ fontSize: 9, color: C.textMuted }}>
            {sessionsLoading ? 'loading…' : `${sessions.length} session${sessions.length === 1 ? '' : 's'}`}
          </div>
        </div>
        {sessionsCollapsed ? null : sessionsLoading ? (
          <div style={{ padding: 12, textAlign: 'center', color: C.textMuted }}>Loading…</div>
        ) : sessions.length === 0 ? (
          <div style={{ padding: 12, textAlign: 'center', color: C.textMuted, fontSize: 10 }}>
            No open sessions.
          </div>
        ) : (
          <div style={{ padding: 4 }}>
            <GhTable id="by_session" prefsPrefix={PREFS} exportPage={PAGE} slim fit compact csvName="PEND_ALC_open_by_session"
              rows={sessions} columns={sessionCols} rowKey={r => `${r.session_id}|${r.source}`} maxHeight={PAIR_H}
              defaultSort={{ key: 'approved_at', dir: 'desc' }}
              rowClass={r => (fSession && fSession === r.session_id ? 'bg-indigo-50' : '')}
              totals={shown => Object.fromEntries(['article_count', 'alloc_qty', 'bdc_qty', 'bdc_in_flight_qty', 'do_qty', 'pend_qty']
                .map(k => [k, shown.reduce((t, r) => t + (r[k] || 0), 0)]))}/>
          </div>
        )}
      </div>
      </div>

      {/* Session trend (2026-11-30): a session's allocation, then its DO / adhoc close day by day */}
      <SessionTrendCard canExport={canExport} onSession={(sid, openOnly) => {
        setFSession(sid); setFClosed(openOnly ? 'open' : 'all'); setGridBumpKey(k => k + 1); toGrid() }}/>

      {/* Pending vs MSA — Gap report. Surfaces open pending qty whose
          RDC+article has NO MSA row (bot mis-allocated) or where the
          MSA pool (STK − HOLD) is smaller than the pending. These are
          the actionable candidates for an Adhoc Close, so the section
          lives right above the detail filters. */}
      <div style={{ background: C.card, border: `1px solid ${C.border}`,
                    borderRadius: 6, overflow: 'hidden', marginBottom: GAP }}>
        <div onClick={() => setGapCollapsed(v => !v)}
             role="button" tabIndex={0}
             onKeyDown={e => { if (e.key === 'Enter' || e.key === ' ') setGapCollapsed(v => !v) }}
             style={{ padding: '5px 8px',
                      borderBottom: gapCollapsed ? 'none' : `1px solid ${C.border}`,
                      display: 'flex', alignItems: 'center', justifyContent: 'space-between',
                      cursor: 'pointer', userSelect: 'none' }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
            {gapCollapsed
              ? <ChevronRight size={12} color={C.textSub}/>
              : <ChevronDown  size={12} color={C.textSub}/>}
            <AlertOctagon size={12} color={C.red}/>
            <div style={{ fontSize: 10, fontWeight: 700, color: C.textSub, letterSpacing: '.05em' }}>
              PENDING vs MSA — GAP REPORT
            </div>
            <div style={{ fontSize: 9, color: C.textMuted, marginLeft: 6 }}>
              open FRESH pending whose MSA stock is missing or smaller than the pending qty (GRT left out)
            </div>
          </div>
          <div style={{ fontSize: 9, color: C.textMuted }}>
            {gapLoading
              ? 'loading…'
              : gapData
                ? `${gapData.summary.rows_total.toLocaleString()} row${gapData.summary.rows_total === 1 ? '' : 's'} · gap ${fmt(gapData.summary.gap_total)}`
                : '—'}
          </div>
        </div>

        {gapCollapsed ? null : (
          <div style={{ padding: 8 }}>
            {/* Summary tiles and the actions on one row (2026-11-27); the actions wrap under the
                tiles on a narrow screen. Clicking a tile toggles its status filter. */}
            <div style={{ display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: GAP, marginBottom: 6 }}>
            <div style={{ flex: '1 1 480px', display: 'grid', gridTemplateColumns: 'repeat(3,minmax(0,1fr))', gap: 6 }}>
              <StatusTile color={C.red} label="TOTAL GAP"
                hint="Open pending qty not covered by current MSA stock"
                rows={gapData?.summary.rows_total || 0}
                qty={gapData?.summary.gap_total || 0}
                active={gapStatusFilter === ''}
                onClick={() => { setGapStatusFilter(''); setGapPage(1) }}/>
              <StatusTile color={C.amber} label="NO MSA"
                hint="Click to filter · article has no MSA row for that RDC (bot mis-allocated)"
                rows={gapData?.summary.rows_no_msa || 0}
                qty={gapData?.summary.gap_no_msa || 0}
                active={gapStatusFilter === 'NO_MSA'}
                onClick={() => { setGapStatusFilter(s => s === 'NO_MSA' ? '' : 'NO_MSA'); setGapPage(1) }}/>
              <StatusTile color={C.blue} label="SHORT (MSA < PEND)"
                hint="Click to filter · MSA stock exists but is less than the pending qty"
                rows={gapData?.summary.rows_short || 0}
                qty={gapData?.summary.gap_short || 0}
                active={gapStatusFilter === 'SHORT'}
                onClick={() => { setGapStatusFilter(s => s === 'SHORT' ? '' : 'SHORT'); setGapPage(1) }}/>
            </div>

            {/* Actions */}
            <div style={{ flex: '1 1 420px', display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 6, justifyContent: 'flex-end' }}>
              <div style={{ fontSize: 9, color: C.textMuted, marginRight: 'auto' }}>
                Honours page-level SRC RDC / MAJ_CAT filters · sorted by{' '}
                <b>{gapSortBy.toUpperCase()}</b> {gapSortDir}
              </div>
              <button style={_btn()} onClick={loadGap} disabled={gapLoading}>
                <RefreshCw size={10}
                  style={{ animation: gapLoading ? 'spin 1s linear infinite' : 'none' }}/>
                Refresh
              </button>
              {canExport && (
                <button onClick={exportGap} disabled={gapExporting || gapLoading}
                  style={_btn('primary')}>
                  <Download size={10}/>
                  {gapExporting ? 'Exporting…' : 'Export CSV'}
                </button>
              )}
              {canExport && (
                <button onClick={downloadGapAdhoc}
                  disabled={!!gapBusy || gapLoading || !gapData?.summary?.rows_total}
                  title={`${gapWhat}: the pending rows to close as an Adhoc Close upload file — check / edit it, then upload it on Adhoc Close › Bulk upload`}
                  style={_btn()}>
                  <FileSpreadsheet size={10}/>
                  {gapBusy === 'file' ? 'Making file…' : 'Adhoc Close file'}
                </button>
              )}
              <button onClick={closeGap}
                disabled={!canAdhoc || !!gapBusy || gapLoading || !gapData?.summary?.rows_total}
                title={canAdhoc
                  ? `${gapWhat}: adhoc close these now — checked first, then you confirm with remarks`
                  : "Needs the 'Delete' (adhoc close) right on Adhoc Close (Settings › Roles)"}
                style={{ ..._btn('danger'), opacity: canAdhoc ? 1 : 0.5 }}>
                <XCircle size={10}/>
                {gapBusy === 'check' ? 'Checking…' : gapBusy === 'close' ? 'Closing…' : 'Adhoc close…'}
              </button>
            </div>
            </div>

            {/* Table */}
            {gapLoading && !gapData ? (
              <div style={{ padding: 12, textAlign: 'center', color: C.textMuted, fontSize: 11 }}>
                Loading gap report…
              </div>
            ) : !gapData || gapData.rows.length === 0 ? (
              <div style={{ padding: 12, textAlign: 'center', fontSize: 11,
                            background: C.green + '12', border: `1px solid ${C.green}40`,
                            borderRadius: 4, color: C.green, fontWeight: 600 }}>
                {gapData && gapData.summary.msa_available === false
                  ? 'ARS_MSA_TOTAL not found — cannot compute MSA-side stock.'
                  : 'No gap. Every open pending qty is fully covered by MSA stock.'}
              </div>
            ) : (
              <>
                <div style={{ maxHeight: '40vh', overflow: 'auto',
                              border: `1px solid ${C.border}`, borderRadius: 4 }}>
                  <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 10 }}>
                    <thead><tr style={{ background: C.bg, position: 'sticky', top: 0 }}>
                      {[
                        ['rdc',            'SRC RDC',     false],   // MSA (dispatch) warehouse
                        ['article_number', 'ARTICLE',     false],
                        ['maj_cat',        'MAJ_CAT',     false],
                        [null,             'CLR',         false],
                        [null,             'STATUS',      false],
                        ['pend_qty',       'PEND',        true],
                        [null,             'STK',         true],
                        [null,             'HOLD',        true],
                        ['available',      'AVAILABLE',   true],
                        ['gap',            'GAP',         true],
                      ].map(([key, label, right], i) => (
                        <th key={i}
                            onClick={key ? () => toggleGapSort(key) : undefined}
                            style={{ padding: '4px 8px',
                                     textAlign: right ? 'right' : 'left',
                                     fontSize: 9, fontWeight: 700, color: C.textSub,
                                     letterSpacing: '.05em', whiteSpace: 'nowrap',
                                     borderBottom: `1px solid ${C.border}`,
                                     cursor: key ? 'pointer' : 'default',
                                     userSelect: 'none' }}>
                          {label}
                          {key && gapSortBy === key && (
                            <span style={{ marginLeft: 4, color: C.primary }}>
                              {gapSortDir === 'asc' ? '↑' : '↓'}
                            </span>
                          )}
                        </th>
                      ))}
                    </tr></thead>
                    <tbody>
                      {gapData.rows.map((r, i) => (
                        <tr key={`${r.rdc}|${r.article_number}`}
                            style={{ borderBottom: `1px solid ${C.border}`,
                                     background: i % 2 === 0 ? '#fff' : C.bg }}>
                          <td style={{ padding: '3px 8px', fontWeight: 600 }}>{r.rdc}</td>
                          <td style={{ padding: '3px 8px', fontFamily: 'monospace', fontSize: 9 }}>
                            {r.article_number}
                          </td>
                          <td style={{ padding: '3px 8px', color: C.textSub }}>{r.maj_cat || '—'}</td>
                          <td style={{ padding: '3px 8px', color: C.textSub }}>{r.clr || '—'}</td>
                          <td style={{ padding: '3px 8px' }}>
                            <span style={{ fontSize: 8, fontWeight: 700, padding: '2px 6px',
                                           borderRadius: 3,
                                           background: r.status === 'NO_MSA' ? C.amber + '22' : C.blue + '22',
                                           color:      r.status === 'NO_MSA' ? C.amber : C.blue }}>
                              {r.status}
                            </span>
                          </td>
                          <td style={{ padding: '3px 8px', textAlign: 'right', fontWeight: 600 }}>
                            {fmt(r.pend_qty)}
                          </td>
                          <td style={{ padding: '3px 8px', textAlign: 'right', color: C.textSub }}>
                            {fmt(r.stk_qty)}
                          </td>
                          <td style={{ padding: '3px 8px', textAlign: 'right', color: C.textMuted }}>
                            {fmt(r.hold_qty)}
                          </td>
                          <td style={{ padding: '3px 8px', textAlign: 'right' }}>
                            {fmt(r.available)}
                          </td>
                          <td style={{ padding: '3px 8px', textAlign: 'right',
                                       fontWeight: 800, color: C.red }}>
                            {fmt(r.gap)}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
                {/* Paging */}
                {gapData.total > gapPageSize && (
                  <div style={{ display: 'flex', alignItems: 'center', gap: 8,
                                marginTop: 8, fontSize: 10, color: C.textSub }}>
                    <span>
                      Page {gapPage} of {Math.ceil(gapData.total / gapPageSize)} ·{' '}
                      {gapData.total.toLocaleString()} rows total
                    </span>
                    <div style={{ flex: 1 }}/>
                    <button style={_btn()}
                      onClick={() => setGapPage(p => Math.max(1, p - 1))}
                      disabled={gapPage <= 1 || gapLoading}>Prev</button>
                    <button style={_btn()}
                      onClick={() => setGapPage(p => p + 1)}
                      disabled={gapPage * gapPageSize >= gapData.total || gapLoading}>Next</button>
                  </div>
                )}
              </>
            )}
          </div>
        )}
      </div>

      {/* Filters */}
      <div style={{ background: C.card, border: `1px solid ${C.border}`, borderRadius: 6,
                    padding: '5px 8px', marginBottom: GAP }}>
        <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', alignItems: 'center' }}>
          <div style={{ fontSize: 9, fontWeight: 700, color: C.textSub, letterSpacing: '.05em' }}>FILTERS</div>
          <div style={{ display: 'flex', alignItems: 'center', gap: 4 }}>
            <label style={{ fontSize: 9, color: C.textMuted }}>From</label>
            <input type="date" value={fDateFrom} onChange={e => setFDateFrom(e.target.value)}
              style={{ ...inp, fontSize: 9 }}/>
          </div>
          <div style={{ display: 'flex', alignItems: 'center', gap: 4 }}>
            <label style={{ fontSize: 9, color: C.textMuted }}>To</label>
            <input type="date" value={fDateTo} onChange={e => setFDateTo(e.target.value)}
              style={{ ...inp, fontSize: 9 }}/>
          </div>
          <input value={fRdc} onChange={e => setFRdc(e.target.value)}
            placeholder="SRC RDC…" title="Dispatch warehouse (SRC_RDC)"
            style={{ ...inp, width: 80 }}/>
          <input value={fMajCat} onChange={e => setFMajCat(e.target.value)}
            placeholder="MAJ_CAT…" style={{ ...inp, width: 100 }}/>
          <select value={fMode} onChange={e => setFMode(e.target.value)} style={inp} title="MODE = ALLOC_MODE">
            <option value="">All Modes</option>
            {modeChoices.map(v => <option key={v} value={v}>{v}</option>)}
          </select>
          <select value={fSource} onChange={e => setFSource(e.target.value)} style={inp} title="SOURCE = where the rows came from">
            <option value="">All Sources</option>
            {sourceChoices.map(v => <option key={v} value={v}>{v}</option>)}
          </select>
          <select value={fAllocType} onChange={e => setFAllocType(e.target.value)} style={inp}>
            <option value="">All Types</option>
            <option value="FRESH">FRESH</option>
            <option value="GRT">GRT</option>
            <option value="FA">FA</option>
            <option value="CONS">CONS</option>
            <option value="LEGACY">Legacy (untyped)</option>
          </select>
          <select value={fClosed} onChange={e => setFClosed(e.target.value)} style={inp}>
            <option value="open">Open only</option>
            <option value="closed">Closed only</option>
            <option value="all">All rows</option>
          </select>
          <input value={fSession} onChange={e => setFSession(e.target.value)}
            placeholder="Session ID…" style={{ ...inp, width: 160 }}/>
          <button style={_btn()}
            onClick={() => setGridBumpKey(k => k + 1)}>
            <RefreshCw size={10}/> Apply
          </button>
          {/* Export current filtered view to CSV — same filters the grid
              is using right now, but uncapped (no page limit). */}
          {canExport && (
            <button onClick={exportFiltered} disabled={exporting === 'filtered'}
              title="Export the current filtered detail rows to CSV"
              style={_btn('primary')}>
              <Download size={10}/>
              {exporting === 'filtered' ? 'Exporting…' : 'Export CSV'}
            </button>
          )}
        </div>
      </div>

      {/* Detail rows — the shared table in server mode: Display, Columns, Autofit, full screen, CSV;
          column filters, search and sort run on the server over every row the filters above pick */}
      <div ref={gridRef} style={{ scrollMarginTop: 8 }}/>
      <SumCard title="DETAIL ROWS"
        sub={rowsData ? `${rowsData.rows_total.toLocaleString('en-IN')} rows match the filters above · column filters, search and sort cover all of them` : 'reading…'}>
        {rowsState.loading && (
          <div style={{ display: 'flex', alignItems: 'center', gap: 6, fontSize: 10, color: C.primary, background: '#eef2ff',
                        border: '1px solid #e0e7ff', borderRadius: 4, padding: '4px 10px', marginBottom: 6 }}>
            <RefreshCw size={11} style={{ animation: 'spin 1s linear infinite' }}/>
            Filtering and sorting every row on the server… {rowsElapsed}s
          </div>
        )}
        {rowsState.error && (
          <div style={{ fontSize: 10, color: C.red, background: '#fef2f2', border: '1px solid #fecaca',
                        borderRadius: 4, padding: '4px 10px', marginBottom: 6 }}>{rowsState.error}</div>
        )}
        {rowsData?.truncated && (
          <div style={{ fontSize: 10, color: '#92400e', background: '#fffbeb', border: '1px solid #fde68a',
                        borderRadius: 4, padding: '4px 10px', marginBottom: 6 }}>
            Showing the first {rowsData.rows.length.toLocaleString('en-IN')} of {rowsData.rows_total.toLocaleString('en-IN')} rows in this order.
            Column filters, the search and the sort run over all {rowsData.rows_total.toLocaleString('en-IN')} rows; the TOTAL row counts all of them
            {canExport ? ', and Export CSV (filters bar) downloads all of them.' : '.'}
          </div>
        )}
        <div style={{ opacity: rowsState.loading && rowsData ? 0.6 : 1 }}>
          <GhTable id="rows" prefsPrefix={PREFS} exportPage={PAGE}
            rows={rowsData?.rows || []} columns={detailCols} totals={rowTotals} rowKey={r => r.id}
            filters={colFilters} onFilters={setColFilters} search={rowSearch} onSearch={setRowSearch}
            sortState={rowSort} onSortState={setRowSort} server={rowServer}
            defaultHidden={['gen_art_number', 'session_id', 'remarks']}
            csvName={canExport && rowsData ? `PEND_ALC_RECO_ROWS_${todayIst().replace(/-/g, '')}.csv` : undefined}
            maxHeight="70vh"
            emptyText={!rowsData ? 'Reading…' : 'No rows match the current filters.'}/>
        </div>
      </SumCard>

      <style>{`@keyframes spin { to { transform: rotate(360deg) } }`}</style>
    </div>
  )
}
