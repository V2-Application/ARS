/**
 * SlotBoardPage — Reports › Slot Board (option slot plan Phase 3).
 *
 * What the Listing run's slot counter wrote (Listing page › Slot counter On). Every store ×
 * MAJ_CAT wall has MJ_OPT_CNT slots; the counter hands them out in allocation's own order:
 *   1 MIX  — MIX pieces ÷ (ACS_D × MIX factor), per bag (range segment with MAJ + RNG)
 *   2 L    — live options (L / RL) take the displays their store pieces fill; ROOM1 = free before allocation
 *     RL   — an RL refill that completes another display takes one more
 *   3 TBC  — a TBC that reaches display takes its slots as RL, else its pieces go to MIX; then MIX again
 *   4 TBL  — new options (NL) round by round in sending order while slots are free
 *   5      — a new option with no free slot (or its grid full) is NO_SLOT: sent, the store places it
 *   END    — TBL sent below display → MIX, last MIX count, OPEN slots with the reason.
 * Report only: nothing here changes what ships.
 *
 * One row per wall (each step's figures in its band); WERKS / MAJ_CAT open the wall's slot
 * lines in a full-screen stacked window (← back / Esc); a NO_SLOT count opens just those
 * lines. NO_SLOT list = every NO_SLOT design of the run store by store (export for the
 * stores with the BDC). Check (current run) replays the count on the working table and
 * lists any wall whose figures differ.
 *
 * access: View = PAGE_SLOT_BOARD; every table is GhTable with exportPage = PAGE_SLOT_BOARD,
 * which shows Export ▾ only with can('PAGE_SLOT_BOARD', 'EXPORT').
 */
import { useCallback, useEffect, useMemo, useState } from 'react'
import toast from 'react-hot-toast'
import { ArrowLeft, CheckCircle2, LayoutGrid, Loader2, RefreshCw } from 'lucide-react'
import { slotBoardAPI } from '@/services/api'
import { GhTable, Fig, Kpi } from '@/components/reports/GhTable'
import { fmtDateTime } from '@/utils/istTime'

const PAGE = 'PAGE_SLOT_BOARD'
const PREFS = 'slotBoard.table.'
const btn = 'inline-flex items-center gap-1 px-2.5 py-1 text-xs border border-gray-300 rounded bg-white hover:bg-gray-50 disabled:opacity-50'
const errText = (e, f = 'Request failed') => (typeof e?.response?.data?.detail === 'string' ? e.response.data.detail : e?.message || f)
const num = v => Number(v) || 0
const sum = keys => shown => Object.fromEntries(keys.map(k => [k, shown.reduce((t, r) => t + num(r[k]), 0)]))
// a confirm dialog or a table popup is open → its own Esc, not this window's
const othersOwnEsc = () => document.querySelector('[role="dialog"][aria-modal="true"]')
  || document.querySelector('.fixed.z-\\[66\\]')

const BAND = {
  wall:  { head: 'bg-[#D9E1F2] text-slate-800', th: 'bg-[#D9E1F2] text-slate-700', line: 'border-l-slate-400' },
  s1:    { head: 'bg-[#FFE699] text-slate-900', th: 'bg-[#FFF2CC] text-slate-700', line: 'border-l-slate-400' },
  s2:    { head: 'bg-[#92D050] text-slate-900', th: 'bg-[#D8EFC4] text-slate-700', line: 'border-l-slate-400' },
  s3:    { head: 'bg-[#9BC2E6] text-slate-900', th: 'bg-[#DDEBF7] text-slate-700', line: 'border-l-slate-400' },
  s4:    { head: 'bg-[#C9A0DC] text-slate-900', th: 'bg-[#EADCF2] text-slate-700', line: 'border-l-slate-400' },
  end:   { head: 'bg-[#F4B183] text-slate-900', th: 'bg-[#FBE5D6] text-slate-700', line: 'border-l-slate-400' },
}
const BANDS = [
  { key: 'wall', label: 'Wall', tip: 'The store × MAJ_CAT wall and its plan (MJ_OPT_CNT slots)', ...BAND.wall },
  { key: 's1', label: '1 · MIX', tip: 'MIX slots = MIX pieces ÷ (ACS_D × MIX factor), per bag', ...BAND.s1 },
  { key: 's2', label: '2 · L / RL', tip: 'Live options take the displays their store pieces fill; ROOM1 = slots free before allocation', ...BAND.s2 },
  { key: 's3', label: '3 · TBC', tip: 'TBC reaching display take slots as RL; the rest go to MIX; ROOM2 = free before new options', ...BAND.s3 },
  { key: 's4', label: '4–5 · TBL', tip: 'New options (NL) round by round in sending order; NO_SLOT = sent with no free slot', ...BAND.s4 },
  { key: 'end', label: 'End', tip: 'Last MIX count, slots used, over plan, OPEN with the reason', ...BAND.end },
]
const WHY = {
  NO_NEED: 'MAJ_CAT need was 0 or less',
  NEED_USED: 'Need met: sent ≥ MJ_MBQ − stock',
  NOTHING_SENT: 'Need left, nothing sent',
  NO_STOCK: 'Need left, sent less than need (no more stock / gates)',
}
const STEP_TIP = {
  '1 MIX': 'Step 1 — MIX', '2 L': 'Step 2 — live option on display', '2 RL': 'Step 2 — RL refill completes another display',
  '3 TBC': 'Step 3 — TBC', '3 MIX': 'Step 3 — MIX again after TBC', '4 TBL': 'Step 4 — new option (NL)',
  '5 NO_SLOT': 'Step 5 — sent, no free slot', 'END MIX': 'End — MIX after TBL below display', END: 'End — OPEN slot',
}
const srcLabel = s => `${s.WHERE === 'current' ? 'Last run' : s.WHERE === 'parked' ? 'Parked' : 'Approved'} · ${s.SESSION_ID || '—'} · ${s.SLOT_STAGE === 'LISTING' ? 'before allocation' : 'final'} · ${num(s.WALLS).toLocaleString('en-IN')} walls`

function StackWindow({ z, title, back, onBack, children }) {
  return (
    <div className="fixed inset-0 bg-white overflow-auto px-3 pb-3" style={{ zIndex: z, margin: 0 }} aria-label={title}>
      <div className="sticky top-0 z-20 -mx-3 mb-3 px-3 py-1.5 bg-indigo-600 text-white flex flex-wrap items-center gap-x-2 gap-y-1 text-xs shadow">
        <button onClick={onBack} title="Back to the window under this one (Esc)"
          className="inline-flex items-center gap-1 px-2 py-0.5 rounded border border-indigo-300 bg-white text-indigo-700 hover:bg-indigo-50">
          <ArrowLeft className="w-3.5 h-3.5" /> {back}
        </button>
        <span className="font-semibold">{title}</span>
        <span className="text-indigo-100">full screen · Esc goes back one window</span>
      </div>
      {children}
    </div>
  )
}

// a count opens its rows (Table Standard 7.7); 0 is plain text with no link
const CountLink = ({ v, onClick, title }) => (num(v) > 0
  ? <button type="button" onClick={onClick} title={title} className="text-indigo-700 underline decoration-dotted"><Fig v={v} /></button>
  : <Fig v={v || 0} />)

function LinesWindow({ wall, src, only, onBack }) {
  const [rows, setRows] = useState(null)
  const [all, setAll] = useState(!only)
  useEffect(() => {
    slotBoardAPI.lines({ werks: wall.WERKS, maj_cat: wall.MAJ_CAT, session_id: src?.SESSION_ID || undefined, where: src?.WHERE })
      .then(({ data }) => setRows(data.data?.rows || []))
      .catch(e => { toast.error(errText(e)); setRows([]) })
  }, [wall, src])
  const shown = useMemo(() => (rows || []).filter(r => all || !only || r.SLOT_TAG === only), [rows, all, only])
  const columns = useMemo(() => [
    { key: 'SLOT_NO', label: 'SLOT', align: 'right', tip: 'Slot number on the wall (empty = NO_SLOT: no slot)' },
    { key: 'SLOT_STEP', label: 'STEP', render: r => <span title={STEP_TIP[r.SLOT_STEP] || ''}>{r.SLOT_STEP}</span> },
    { key: 'LINE', label: 'LINE', value: r => (num(r.LINE_OF) > 1 ? `${r.LINE_NO} of ${r.LINE_OF}` : ''), tip: 'A design on several slots: which one of them' },
    { key: 'GEN_ART_NUMBER', label: 'GEN_ART', cls: 'font-mono', value: r => (r.GEN_ART_NUMBER == null ? '' : String(r.GEN_ART_NUMBER)) },
    { key: 'CLR', label: 'CLR' },
    { key: 'MIX_BAG', label: 'MIX BAG', tip: 'The MIX bag (range segment with MAJ + RNG)' },
    { key: 'SLOT_TAG', label: 'TAG', tip: 'MIX / L / RL / WRL / NL / NO_SLOT / OPEN (a design shows its final status)' },
    { key: 'PCS', label: 'PCS', align: 'right', tip: 'Pieces on the wall for the design (stock + sent), on its first slot line' },
    { key: 'SLOT_OVER', label: 'OVER', align: 'right', tip: '1 = past the plan' },
    { key: 'SLOT_HALF', label: '½', align: 'right', tip: '1 = half slot (two designs share one)' },
    { key: 'SLOT_NOTE', label: 'NOTE', wrap: true },
  ], [])
  const w = wall
  return (
    <StackWindow z={61} title={`${w.WERKS} · ${w.MAJ_CAT} — slot lines`} back="Slot Board" onBack={onBack}>
      <div className="flex flex-wrap gap-2 mb-2">
        <Kpi label="PLAN" value={<Fig v={w.MJ_SLOT_PLAN} />} tip="MJ_OPT_CNT" />
        <Kpi label="MIX" value={<Fig v={w.MJ_SLOT_MIX ?? w.MJ_SLOT_MIX1} />} />
        <Kpi label="L" value={<Fig v={w.MJ_SLOT_L} />} />
        <Kpi label="FREE BEFORE ALLOC" value={<Fig v={w.MJ_SLOT_ROOM1} />} />
        <Kpi label="NL" value={<Fig v={w.MJ_SLOT_NL} />} />
        {num(w.MJ_SLOT_FILL) > 0 && <Kpi label="OPEN-SLOT FILL" value={<Fig v={w.MJ_SLOT_FILL} />} tip="Of the NL: slots the open-slot fill filled after the need was used up" />}
        <Kpi label="NO_SLOT" value={<Fig v={w.MJ_SLOT_NOSLOT} />} />
        <Kpi label="USED" value={<Fig v={w.MJ_SLOT_USED} />} />
        <Kpi label="OPEN" value={<Fig v={w.MJ_SLOT_OPEN} />} sub={w.MJ_SLOT_OPEN_WHY ? WHY[w.MJ_SLOT_OPEN_WHY] || w.MJ_SLOT_OPEN_WHY : ''} />
      </div>
      {only && (
        <label className="flex items-center gap-1 text-xs text-gray-600 mb-1 cursor-pointer">
          <input type="checkbox" checked={all} onChange={e => setAll(e.target.checked)} /> Every slot line (not only {only})
        </label>
      )}
      <GhTable id="lines" prefsPrefix={PREFS} exportPage={PAGE} slim compact rows={shown} columns={columns}
        rowKey={(r, i) => `${r.SLOT_NO ?? 'x'}|${r.LINE_NO}|${i}`} maxHeight="calc(100vh - 170px)"
        csvName={`slot_lines_${w.WERKS}_${w.MAJ_CAT}`}
        rowClass={r => (r.SLOT_TAG === 'NO_SLOT' ? 'bg-red-50' : r.SLOT_TAG === 'OPEN' ? 'bg-gray-50' : r.SLOT_OVER ? 'bg-amber-50' : '')}
        emptyText={rows ? 'No slot lines (the count before allocation has none — they come with the final count)' : 'Reading…'} />
    </StackWindow>
  )
}

function CheckWindow({ result, onBack }) {
  const columns = useMemo(() => [
    { key: 'WERKS', label: 'WERKS' }, { key: 'MAJ_CAT', label: 'MAJ_CAT' },
    { key: 'COLUMN', label: 'FIGURE' },
    { key: 'STORED', label: 'STORED BY THE RUN', value: r => String(r.STORED ?? '') },
    { key: 'REPLAY', label: 'REPLAY NOW', value: r => String(r.REPLAY ?? '') },
  ], [])
  return (
    <StackWindow z={61} title="Check — replay of the last run's count" back="Slot Board" onBack={onBack}>
      <div className={`mb-2 px-3 py-2 rounded border text-sm ${result.same ? 'bg-green-50 border-green-200 text-green-800' : 'bg-amber-50 border-amber-200 text-amber-900'}`}>
        {result.same
          ? <><CheckCircle2 className="inline w-4 h-4 mr-1" />Same — {num(result.walls).toLocaleString('en-IN')} walls replayed on the working table; every step figure matches what the run stored.</>
          : <>{result.differences.length.toLocaleString('en-IN')} figures differ in {num(result.walls).toLocaleString('en-IN')} walls (replayed {num(result.replayed).toLocaleString('en-IN')}). The working table may have changed since the run.</>}
        <span className="ml-2 text-xs text-gray-500">run {result.session_id || '—'} · {result.stage === 'LISTING' ? 'before allocation' : 'final'} · {result.seconds}s</span>
      </div>
      {!result.same && (
        <GhTable id="check" prefsPrefix={PREFS} exportPage={PAGE} slim compact rows={result.differences} columns={columns}
          rowKey={(r, i) => `${r.WERKS}|${r.MAJ_CAT}|${r.COLUMN}|${i}`} maxHeight="calc(100vh - 140px)" csvName="slot_check" />
      )}
    </StackWindow>
  )
}

export default function SlotBoardPage() {
  const [sources, setSources] = useState(null)
  const [srcKey, setSrcKey] = useState('')
  const [tab, setTab] = useState('walls')
  const [walls, setWalls] = useState(null)
  const [noslot, setNoslot] = useState(null)
  const [loading, setLoading] = useState(false)
  const [drill, setDrill] = useState(null)        // { wall, only }
  const [checking, setChecking] = useState(false)
  const [checkRes, setCheckRes] = useState(null)

  const keyOf = s => `${s.WHERE}|${s.SESSION_ID || ''}`
  const src = useMemo(() => (sources || []).find(s => keyOf(s) === srcKey) || (sources || [])[0] || null, [sources, srcKey])

  const loadSources = useCallback(async () => {
    try {
      const { data } = await slotBoardAPI.sources()
      setSources(data.data || [])
    } catch (e) { toast.error(errText(e)); setSources([]) }
  }, [])
  useEffect(() => { loadSources() }, [loadSources])

  const load = useCallback(async () => {
    if (!src) { setWalls([]); setNoslot([]); return }
    setLoading(true)
    const p = { session_id: src.SESSION_ID || undefined, where: src.WHERE }
    try {
      if (tab === 'walls') {
        const { data } = await slotBoardAPI.walls(p)
        setWalls(data.data?.rows || [])
      } else {
        const { data } = await slotBoardAPI.noslot(p)
        setNoslot(data.data?.rows || [])
      }
    } catch (e) { toast.error(errText(e)) }
    setLoading(false)
  }, [src, tab])
  useEffect(() => { load() }, [load])

  useEffect(() => {
    const onKey = e => {
      if (e.key !== 'Escape' || othersOwnEsc()) return
      if (drill) setDrill(null)
      else if (checkRes) setCheckRes(null)
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [drill, checkRes])

  const runCheck = async () => {
    setChecking(true)
    try {
      const { data } = await slotBoardAPI.check()
      setCheckRes(data.data)
    } catch (e) { toast.error(errText(e)) }
    setChecking(false)
  }

  const open = (wall, only) => setDrill({ wall, only })
  const final = src?.SLOT_STAGE !== 'LISTING'

  const wallCols = useMemo(() => {
    const key = (k, label) => ({ key: k, label, band: 'wall',
      render: r => <button type="button" className="text-indigo-700 underline decoration-dotted" onClick={() => open(r)} title="Open the wall's slot lines">{r[k]}</button> })
    const f = (k, label, band, tip, extra = {}) => ({ key: k, label, band, tip, align: 'right', ...extra })
    return [
      key('WERKS', 'WERKS'), key('MAJ_CAT', 'MAJ_CAT'),
      f('ACS_D', 'ACS_D', 'wall', 'Display quantity per slot (default when 0)'),
      f('MIX_F', 'MIX F', 'wall', 'MIX factor used'),
      f('MJ_SLOT_PLAN', 'PLAN', 'wall', 'MJ_OPT_CNT — slots on the wall'),
      f('MJ_SLOT_MIX1', 'MIX', 's1', 'MIX slots before anything else'),
      f('MJ_SLOT_L', 'L', 's2', 'Slots the live options (L / RL) fill'),
      f('MJ_SLOT_ROOM1', 'FREE', 's2', 'Slots free before allocation'),
      f('MJ_SLOT_RLX', 'RL +', 's2', 'More slots: RL refills that complete another display'),
      f('MJ_SLOT_TBC', 'TBC', 's3', 'Slots TBC options take (as RL)'),
      f('MJ_SLOT_MIX2', 'MIX +', 's3', 'More MIX slots from TBC below display'),
      f('MJ_SLOT_ROOM2', 'FREE', 's3', 'Slots free before new options'),
      f('MJ_SLOT_NL', 'NL', 's4', 'Slots new options (NL) take'),
      f('MJ_SLOT_FILL', 'FILL', 's4', 'Of the NL: slots the open-slot fill filled (need used up, slots still open)'),
      f('MJ_SLOT_NOSLOT', 'NO_SLOT', 's4', 'New options sent with no free slot — click to see them',
        { render: r => <CountLink v={r.MJ_SLOT_NOSLOT} onClick={() => open(r, 'NO_SLOT')} title="Open the NO_SLOT lines" /> }),
      f('MJ_SLOT_HALF', '½', 's4', 'Half slots used (two designs share one)'),
      f('MJ_SLOT_MIX3', 'MIX +', 'end', 'More MIX slots from TBL below display'),
      f('MJ_SLOT_MIX', 'MIX TOTAL', 'end', 'MIX slots at the end'),
      f('MJ_MIX_STK', 'MIX PCS', 'end', 'MIX pieces at the end'),
      f('MJ_SLOT_USED', 'USED', 'end', 'Slots handed out'),
      f('MJ_SLOT_OVER', 'OVER', 'end', 'Slots past the plan'),
      f('MJ_SLOT_OPEN', 'OPEN', 'end', 'Slots left free — click to see the wall',
        { render: r => <CountLink v={r.MJ_SLOT_OPEN} onClick={() => open(r, 'OPEN')} title="Open the OPEN lines" /> }),
      { key: 'MJ_SLOT_OPEN_WHY', label: 'WHY OPEN', band: 'end', render: r => <span title={WHY[r.MJ_SLOT_OPEN_WHY] || ''}>{r.MJ_SLOT_OPEN_WHY || ''}</span> },
      f('MJ_SLOT_NEED', 'NEED', 'end', 'MJ_MBQ − MAJ_CAT stock at the start'),
      f('MJ_SLOT_SENT', 'SENT', 'end', 'Pieces sent to the wall'),
    ]
  }, [])
  const listingOnly = ['MJ_SLOT_RLX', 'MJ_SLOT_TBC', 'MJ_SLOT_MIX2', 'MJ_SLOT_ROOM2', 'MJ_SLOT_NL', 'MJ_SLOT_FILL', 'MJ_SLOT_NOSLOT',
    'MJ_SLOT_HALF', 'MJ_SLOT_MIX3', 'MJ_SLOT_MIX', 'MJ_MIX_STK', 'MJ_SLOT_OPEN', 'MJ_SLOT_OPEN_WHY', 'MJ_SLOT_NEED', 'MJ_SLOT_SENT']
  const shownWallCols = useMemo(() => (final ? wallCols : wallCols.filter(c => !listingOnly.includes(c.key))), [final, wallCols]) // eslint-disable-line react-hooks/exhaustive-deps

  const noslotCols = useMemo(() => [
    { key: 'WERKS', label: 'WERKS' }, { key: 'MAJ_CAT', label: 'MAJ_CAT',
      render: r => <button type="button" className="text-indigo-700 underline decoration-dotted" title="Open the wall's NO_SLOT lines"
        onClick={() => open({ WERKS: r.WERKS, MAJ_CAT: r.MAJ_CAT }, 'NO_SLOT')}>{r.MAJ_CAT}</button> },
    { key: 'GEN_ART_NUMBER', label: 'GEN_ART', cls: 'font-mono', value: r => String(r.GEN_ART_NUMBER ?? '') },
    { key: 'CLR', label: 'CLR' },
    { key: 'PCS', label: 'PCS', align: 'right', tip: 'Pieces on the wall for the design (stock + sent)' },
    { key: 'SLOT_HALF', label: '½', align: 'right', tip: '1 = would take half a slot' },
    { key: 'SLOT_NOTE', label: 'WHY', wrap: true, tip: 'No free slot, or the grid value is full' },
  ], [])

  const k = useMemo(() => {
    const r = walls || []
    const t = c => r.reduce((a, x) => a + num(x[c]), 0)
    return { walls: r.length, plan: t('MJ_SLOT_PLAN'), mix: t(final ? 'MJ_SLOT_MIX' : 'MJ_SLOT_MIX1'), l: t('MJ_SLOT_L'),
      free1: t('MJ_SLOT_ROOM1'), nl: t('MJ_SLOT_NL'), fill: t('MJ_SLOT_FILL'), noslot: t('MJ_SLOT_NOSLOT'), used: t('MJ_SLOT_USED'),
      over: t('MJ_SLOT_OVER'), open: t('MJ_SLOT_OPEN') }
  }, [walls, final])

  return (
    <div className="p-3 space-y-2 text-sm">
      <div className="flex flex-wrap items-center gap-2">
        <LayoutGrid className="w-5 h-5 text-teal-700" />
        <h1 className="text-lg font-bold text-gray-900">Slot Board</h1>
        <span className="text-xs text-gray-500">store × MAJ_CAT walls · what the Listing run's slot counter counted · report only</span>
        <div className="flex-1" />
        <select className="text-xs border border-gray-300 rounded px-2 py-1 max-w-[460px]" value={src ? keyOf(src) : ''}
          onChange={e => { setSrcKey(e.target.value); setWalls(null); setNoslot(null) }} aria-label="Run">
          {(sources || []).map(s => <option key={keyOf(s)} value={keyOf(s)}>{srcLabel(s)}</option>)}
        </select>
        <button className={btn} onClick={() => { loadSources(); load() }} disabled={loading} title="Read again">
          {loading ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <RefreshCw className="w-3.5 h-3.5" />} Refresh
        </button>
        <button className={btn} onClick={runCheck} disabled={checking || src?.WHERE !== 'current'}
          title={src?.WHERE !== 'current' ? 'Check replays the last run only' : 'Replay the last run\'s count on the working table (writes nothing) and compare every step figure'}>
          {checking ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <CheckCircle2 className="w-3.5 h-3.5" />} Check
        </button>
      </div>

      {sources && !sources.length && (
        <div className="px-3 py-2 rounded border border-gray-200 bg-gray-50 text-gray-700">
          No slot count yet. Turn on Listing page › Slot counter and run Listing — the run counts every wall's slots before and after allocation.
        </div>
      )}

      {src && (<>
        <div className="text-xs text-gray-500">
          {src.WHERE === 'current' ? 'Last run' : src.WHERE === 'parked' ? `Parked run (${src.STATUS || 'PARKED'})` : 'Approved run'} {src.SESSION_ID || ''} ·
          {' '}{final ? 'final count (after allocation)' : 'count before allocation — steps 1–2 only'} · counted {fmtDateTime(src.AT, { seconds: false })}
        </div>
        <div className="flex flex-wrap gap-2">
          <Kpi label="WALLS" value={<Fig v={k.walls} />} />
          <Kpi label="PLAN" value={<Fig v={k.plan} />} tip="Σ MJ_OPT_CNT" />
          <Kpi label="MIX" value={<Fig v={k.mix} />} />
          <Kpi label="L" value={<Fig v={k.l} />} />
          <Kpi label="FREE BEFORE ALLOC" value={<Fig v={k.free1} />} tip="Slots free after MIX and live options" />
          {final && <>
            <Kpi label="NL" value={<Fig v={k.nl} />} />
            {k.fill > 0 && <Kpi label="OPEN-SLOT FILL" value={<Fig v={k.fill} />} tip="Of the NL: slots the open-slot fill filled" />}
            <Kpi label="NO_SLOT" value={<Fig v={k.noslot} />} onClick={k.noslot ? () => setTab('noslot') : undefined} tip="Open the NO_SLOT list" />
            <Kpi label="USED" value={<Fig v={k.used} />} />
            <Kpi label="OVER" value={<Fig v={k.over} />} />
            <Kpi label="OPEN" value={<Fig v={k.open} />} />
          </>}
        </div>
        <div className="flex gap-1 border-b border-gray-200">
          {[['walls', 'Walls'], ['noslot', 'NO_SLOT list']].map(([v, l]) => (
            <button key={v} onClick={() => setTab(v)} disabled={v === 'noslot' && !final}
              title={v === 'noslot' && !final ? 'NO_SLOT comes with the final count' : ''}
              className={`px-3 py-1 text-xs border-b-2 -mb-px disabled:opacity-40 ${tab === v ? 'border-teal-600 text-teal-800 font-bold' : 'border-transparent text-gray-600 hover:text-gray-900'}`}>{l}</button>
          ))}
        </div>
        {tab === 'walls' ? (
          <GhTable key={`walls_${final}`} id="walls" prefsPrefix={PREFS} exportPage={PAGE} compact rows={walls || []} columns={shownWallCols}
            bands={BANDS} rowKey={r => `${r.WERKS}|${r.MAJ_CAT}`} stickyFirst maxHeight="calc(100vh - 290px)" csvName="slot_board_walls"
            rowClass={r => (num(r.MJ_SLOT_NOSLOT) > 0 ? 'bg-red-50/40' : num(r.MJ_SLOT_OVER) > 0 ? 'bg-amber-50/50' : '')}
            totals={sum(['MJ_SLOT_PLAN', 'MJ_SLOT_MIX1', 'MJ_SLOT_L', 'MJ_SLOT_ROOM1', 'MJ_SLOT_RLX', 'MJ_SLOT_TBC', 'MJ_SLOT_MIX2',
              'MJ_SLOT_ROOM2', 'MJ_SLOT_NL', 'MJ_SLOT_FILL', 'MJ_SLOT_NOSLOT', 'MJ_SLOT_HALF', 'MJ_SLOT_MIX3', 'MJ_SLOT_MIX', 'MJ_MIX_STK',
              'MJ_SLOT_USED', 'MJ_SLOT_OVER', 'MJ_SLOT_OPEN', 'MJ_SLOT_NEED', 'MJ_SLOT_SENT'])}
            emptyText={walls ? 'No walls in your data scope' : 'Reading…'} />
        ) : (
          <>
            <div className="text-xs text-gray-600">New options sent to a wall with no free slot (or with their grid value full): the store places them itself. Filter a store and export the list to send with its BDC.</div>
            <GhTable id="noslot" prefsPrefix={PREFS} exportPage={PAGE} compact rows={noslot || []} columns={noslotCols}
              rowKey={(r, i) => `${r.WERKS}|${r.MAJ_CAT}|${r.GEN_ART_NUMBER}|${r.CLR}|${i}`} maxHeight="calc(100vh - 310px)"
              csvName={`no_slot_${src.SESSION_ID || 'run'}`} defaultSort={{ key: 'WERKS', dir: 'asc' }}
              totals={sum(['PCS'])} emptyText={noslot ? 'No NO_SLOT design in this run (in your data scope)' : 'Reading…'} />
          </>
        )}
      </>)}

      {drill && <LinesWindow wall={drill.wall} only={drill.only} src={src} onBack={() => setDrill(null)} />}
      {checkRes && <CheckWindow result={checkRes} onBack={() => setCheckRes(null)} />}
    </div>
  )
}
