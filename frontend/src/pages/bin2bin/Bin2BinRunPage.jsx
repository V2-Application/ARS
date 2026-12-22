import { useCallback, useEffect, useMemo, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { Cpu, Boxes, Store, Layers, Ruler, Gauge, Warehouse, Home, Globe, PlayCircle, FlaskConical, Pause, Play, Square, XCircle,
  Settings2, LineChart } from 'lucide-react'
import toast from 'react-hot-toast'
import { bin2binAPI } from '@/services/api'
import useAuthStore from '@/store/authStore'
import { C } from '@/theme/colors'
import { Panel, Banner, Kpi, Btn, Chip, DataTable, OptionTiles, Sub, n, ago, errText, ExportPage } from '@/components/sz1/Sz1Ui'
import { BbaHeader, CheckList, Progress, useJobPoll, Field, inputStyle, passList, fmtPct, RULE_HELP, StatusBadge } from '@/components/bin2bin/BbaUi'

// BIN2BIN ALC — 2 · Run Allocation. Choose how bins find stores (saved settings
// pre-fill everything but the warehouse rule, which every run must choose),
// sweep the thresholds in memory, then run a session — or a dry run that writes
// nothing but the session record. Spec: docs/BIN2BIN_ALC_BLUEPRINT.md §5–§6, §15.4.

const RUN_KEYS = ['STRATEGY', 'ALLOC_LEVEL', 'STORE_PICK', 'THRESHOLD_PATTERN', 'THRESHOLD_START', 'THRESHOLD_MIN', 'THRESHOLD_STEP',
                  'CASCADE_NESTING', 'BIN_ORDER', 'STORE_ORDER', 'RANDOM_SEED', 'MAX_BINS_PER_STORE', 'MAX_STORE_EXCESS_PCT', 'MIN_BIN_QTY',
                  'LOG_MODE', 'LOG_TOP_N']

const NO_RUN = 'Needs the Run permission on BIN2BIN ALC › 2 · Run Allocation (Settings → Roles)'

export default function Bin2BinRunPage() {
  return <ExportPage id="PAGE_BBA_RUN"><Bin2BinRunPageBody /></ExportPage>
}

function Bin2BinRunPageBody() {
  const nav = useNavigate()
  const mayRun = useAuthStore(s => s.can('PAGE_BBA_RUN', 'RUN'))     // start a run, pause / resume / stop / cancel it
  const [pack, setPack] = useState(undefined)
  const [form, setForm] = useState(null)
  const [rule, setRule] = useState(null)
  const [gates, setGates] = useState(null)
  const [sim, setSim] = useState(null)
  const [simBusy, setSimBusy] = useState(false)
  const [note, setNote] = useState('')
  const [sid, setSid] = useState(null)
  const [advanced, setAdvanced] = useState(false)
  const set = (k, v) => setForm(f => ({ ...f, [k]: v }))

  const load = useCallback(async () => {
    try {
      const [{ data: p }, { data: s }, { data: ss }] = await Promise.all([bin2binAPI.packCurrent(), bin2binAPI.settings(), bin2binAPI.sessions(1)])
      setPack(p.data)
      setForm(f => f || Object.fromEntries(RUN_KEYS.map(k => [k, s.data.values[k]])))
      const last = ss.data?.[0]
      if (last && ['RUNNING', 'PAUSED'].includes(last.STATUS)) setSid(last.SESSION_ID)
    } catch (e) { toast.error(errText(e, 'Could not load the run page')) }
  }, [])
  useEffect(() => { load() }, [load])
  useEffect(() => {
    if (pack === undefined) return
    bin2binAPI.gates(pack?.BUILD_ID, rule || undefined).then(({ data: r }) => setGates(r.data)).catch(() => setGates(null))
  }, [pack, rule, sid])

  const run = useJobPoll(bin2binAPI.run, sid, row => {
    if (row.STATUS === 'PARKED' || row.STATUS === 'DONE') toast.success(`Session ${row.SESSION_ID} ${row.STATUS === 'DONE' ? '(dry run) ' : ''}finished`)
    else toast(`Session ${row.SESSION_ID}: ${row.STATUS}`)
    bin2binAPI.gates(pack?.BUILD_ID, rule || undefined).then(({ data: r }) => setGates(r.data)).catch(() => {})
  })

  const passes = useMemo(() => form ? passList(form.THRESHOLD_PATTERN, form.THRESHOLD_START, form.THRESHOLD_MIN, form.THRESHOLD_STEP) : [], [form])
  const phases = form?.ALLOC_LEVEL === 'MAJ_CAT_SIZE' ? ['SIZE', 'MAJ_CAT'] : form?.ALLOC_LEVEL === 'SIZE' ? ['SIZE'] : ['MAJ_CAT']
  const settingsBody = () => Object.fromEntries(RUN_KEYS.map(k => [k, form[k]]))

  const simulate = async () => {
    if (!rule) return toast.error('Choose which warehouse may ship first')
    setSimBusy(true)
    try { const { data: r } = await bin2binAPI.simulate({ pack_id: pack?.BUILD_ID, warehouse_rule: rule, settings: settingsBody() }); setSim(r.data) }
    catch (e) { toast.error(errText(e, 'Simulate failed')) } finally { setSimBusy(false) }
  }
  const start = async dry => {
    try {
      const { data: r } = await bin2binAPI.startRun({ pack_id: pack?.BUILD_ID, warehouse_rule: rule, settings: settingsBody(), dry_run: dry, note })
      toast.success(r.message)
      setSid(r.data.session_id)
    } catch (e) { toast.error(errText(e, 'Could not start the run')) }
  }
  const control = async action => {
    try { await bin2binAPI.runControl(sid, action); toast(`${action[0].toUpperCase()}${action.slice(1)} requested`) }
    catch (e) { toast.error(errText(e, 'Control failed')) }
  }

  const live = run && ['RUNNING', 'PAUSED'].includes(run.STATUS)
  const pg = run?.PROGRESS || {}

  return (
    <div className="space-y-3" style={{ paddingBottom: 12 }}>
      <BbaHeader current="run" title="2 · Run Allocation" onRefresh={load}
        state={{ prepare: pack && !pack.stale ? 'done' : 'warn', run: live ? 'running' : undefined }}
        subtitle="Each bin goes WHOLE to one store, and only if that store needs at least the threshold share of it. Choose the rules, sweep the thresholds, then run." />

      {pack === null && <Banner tone="amber" label="No pack" text="Prepare the inputs and freeze a pack first." action={<Btn kind="primary" onClick={() => nav('/bin2bin/prepare')}>Prepare inputs</Btn>} />}
      {pack && (
        <Banner tone={pack.stale ? 'amber' : 'green'} label={`Pack #${pack.BUILD_ID}`}
          text={pack.stale ? `Out of date: ${pack.stale_reasons.join('; ')}. Freeze a new pack.`
            : `${n(pack.SUMMARY?.totals?.bins)} bins · ${n(pack.SUMMARY?.totals?.units)} units · ${n(pack.SUMMARY?.totals?.stores)} stores · ${n(pack.SUMMARY?.totals?.req_mj)} units of requirement · frozen ${ago(pack.STARTED_AT)}`}
          action={pack.stale && <Btn onClick={() => nav('/bin2bin/prepare?tab=D')}>Validate & freeze</Btn>} />
      )}

      {form && (
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(min(460px, 100%), 1fr))', gap: 12, alignItems: 'start' }}>
          <Panel title="How bins find stores" icon={Settings2} collapseKey="bba-run-form">
            <div style={{ display: 'grid', gap: 14 }}>
              <Field label="Strategy">
                <OptionTiles value={form.STRATEGY} onChange={v => set('STRATEGY', v)} cols={2} options={[
                  { key: 'ONE_BIN_ALL_STORES', name: 'One bin → best store', icon: Boxes, tag: 'walk bins; each takes the store it fits best',
                    help: 'Bins in bin order. Every allowed store is scored; the highest eligibility at or above the threshold wins. A tie goes to the store that needs the bin’s categories most, then to the biggest total requirement.' },
                  { key: 'ONE_STORE_ALL_BINS', name: 'One store → best bins', icon: Store, tag: 'walk stores, highest demand first; each takes its best bins',
                    help: 'Stores from the biggest total requirement down. Each takes its best-fitting bins one at a time until none reaches the threshold.' }]} />
              </Field>
              <Field label="Match level">
                <OptionTiles value={form.ALLOC_LEVEL} onChange={v => set('ALLOC_LEVEL', v)} cols={3} options={[
                  { key: 'MAJ_CAT', name: 'MAJ_CAT', icon: Layers, tag: 'category only', help: 'A bin’s units count toward the store’s category requirement, any size.' },
                  { key: 'SIZE', name: 'MAJ_CAT × size', icon: Ruler, tag: 'exact size', help: 'Units count only toward the same category AND size.' },
                  { key: 'MAJ_CAT_SIZE', name: 'Size, then MAJ_CAT', icon: Layers, tag: 'two phases', help: 'A size phase first (tight fit), then a category phase on the bins still left.' }]} />
              </Field>
              <Field label="Threshold" tip="Eligibility % = units of the bin the store needs ÷ all units in the bin.">
                <OptionTiles value={form.THRESHOLD_PATTERN} onChange={v => set('THRESHOLD_PATTERN', v)} cols={2} options={[
                  { key: 'FIXED', name: 'Fixed', icon: Gauge, tag: 'one threshold', help: 'One pass at the start threshold.' },
                  { key: 'CASCADING', name: 'Cascading', icon: LineChart, tag: 'step down, retry what is left', help: 'Start high; bins left over are retried at each lower step down to the minimum. Bins placed earlier stay placed.' }]} />
                <div style={{ display: 'flex', gap: 10, alignItems: 'flex-end', marginTop: 8, flexWrap: 'wrap' }}>
                  <Field label="Start %" width={90}><input type="number" style={inputStyle} value={form.THRESHOLD_START} onChange={e => set('THRESHOLD_START', e.target.value)} /></Field>
                  {form.THRESHOLD_PATTERN === 'CASCADING' && <>
                    <Field label="Minimum %" width={90}><input type="number" style={inputStyle} value={form.THRESHOLD_MIN} onChange={e => set('THRESHOLD_MIN', e.target.value)} /></Field>
                    <Field label="Step" width={80}><input type="number" style={inputStyle} value={form.THRESHOLD_STEP} onChange={e => set('THRESHOLD_STEP', e.target.value)} /></Field>
                  </>}
                  <div style={{ fontSize: 12, color: C.textSub, paddingBottom: 6 }}>
                    Passes: {passes.length ? phases.map(ph => passes.map(t => `${ph === 'SIZE' ? 'SZ' : 'MJ'}@${t}`).join(' → ')).join(' → ') : <b style={{ color: C.red }}>minimum is above start</b>}
                  </div>
                </div>
              </Field>
              <Field label={<span>Which warehouse may ship <span style={{ color: C.red }}>· required, nothing pre-selected</span></span>}
                tip="There is no default: a default of ‘any warehouse’ once shipped half of GRT ALC’s units across RDCs.">
                <OptionTiles value={rule} onChange={setRule} cols={3} options={[
                  { key: 'SAME', name: 'Own RDC only', icon: Warehouse, tag: 'never crosses', help: RULE_HELP.SAME },
                  { key: 'HOME_FIRST', name: 'Own RDC first', icon: Home, tag: 'other RDCs as a fallback', help: RULE_HELP.HOME_FIRST },
                  { key: 'ANY', name: 'All RDCs', icon: Globe, tag: 'all stores compete', help: RULE_HELP.ANY }]} />
              </Field>
              <button type="button" onClick={() => setAdvanced(a => !a)}
                style={{ textAlign: 'left', border: 'none', background: 'none', color: C.primary, fontWeight: 700, fontSize: 12.5, cursor: 'pointer', padding: 0 }}>
                {advanced ? '▾' : '▸'} Advanced: store pick, order, caps, log
              </button>
              {advanced && (
                <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(180px, 1fr))', gap: 10 }}>
                  <Sel label="Store pick" v={form.STORE_PICK} on={v => set('STORE_PICK', v)} opts={[['BEST_FIT', 'Best fit (highest %)'], ['FIRST_FIT', 'Any eligible (highest demand)']]} />
                  <Sel label="Bin order" v={form.BIN_ORDER} on={v => set('BIN_ORDER', v)} opts={[['BIN_CODE', 'Bin code'], ['QTY_DESC', 'Biggest bins first'], ['QTY_ASC', 'Smallest bins first'], ['FEWEST_CANDIDATES', 'Fewest candidate stores first']]} />
                  <Sel label="Store order" v={form.STORE_ORDER === 'SCOPE_SEQ' ? 'REQ_DESC' : form.STORE_ORDER} on={v => set('STORE_ORDER', v)} opts={[['REQ_DESC', 'Highest demand first'], ['RANDOM', 'Random (seed, what-if)']]} />
                  <Sel label="Cascade order" v={form.CASCADE_NESTING} on={v => set('CASCADE_NESTING', v)} opts={[['PHASE_THEN_THRESHOLD', 'Phase, then thresholds'], ['THRESHOLD_THEN_PHASE', 'Threshold, then phases']]} />
                  <Num label="Random seed" v={form.RANDOM_SEED} on={v => set('RANDOM_SEED', v)} />
                  <Num label="Max bins per store (0 = none)" v={form.MAX_BINS_PER_STORE} on={v => set('MAX_BINS_PER_STORE', v)} />
                  <Num label="Max store excess % (0 = off)" v={form.MAX_STORE_EXCESS_PCT} on={v => set('MAX_STORE_EXCESS_PCT', v)} />
                  <Num label="Smallest bin (units)" v={form.MIN_BIN_QTY} on={v => set('MIN_BIN_QTY', v)} />
                  <Sel label="Eligibility log" v={form.LOG_MODE} on={v => set('LOG_MODE', v)} opts={[['TOP_N', 'Top candidates'], ['WINNERS', 'Winners only'], ['ALL', 'All (capped)'], ['OFF', 'Off']]} />
                  {form.LOG_MODE === 'TOP_N' && <Num label="Candidates kept per bin" v={form.LOG_TOP_N} on={v => set('LOG_TOP_N', v)} />}
                </div>
              )}
            </div>
          </Panel>

          <div className="space-y-3">
            <Panel title="Threshold simulator" icon={LineChart} collapseKey="bba-run-sim"
              tip="One fixed-threshold run per level, in memory — nothing is written. Bars: bins aligned · line: excess %."
              right={<Btn icon={FlaskConical} busy={simBusy} disabled={!pack || pack.stale || !rule} onClick={simulate}
                tip={rule ? 'Sweep 95 → 50 %' : 'Choose a warehouse rule first'}>Simulate 95 → 50</Btn>}>
              {!sim && <div style={{ fontSize: 12.5, color: C.textMuted }}>Sweep the thresholds to see the trade-off: lower thresholds move more bins with more excess.</div>}
              {sim && <SweepChart levels={sim.levels} chosen={+form.THRESHOLD_MIN && form.THRESHOLD_PATTERN === 'CASCADING' ? +form.THRESHOLD_MIN : +form.THRESHOLD_START} />}
              {sim && <div style={{ marginTop: 8 }}><DataTable rows={sim.levels.map(r => ({ THRESHOLD: r.threshold, BINS_ALIGNED: r.bins_aligned, ALIGNED_PCT: r.aligned_pct,
                UNITS: r.qty_aligned, EXCESS_PCT: r.excess_pct, REQ_FILL_PCT: r.req_fill_pct, STORES: r.stores_served, CROSS_RDC_BINS: r.cross_rdc_bins }))}
                maxHeight={260} exportName="BIN2BIN_threshold_sweep.csv" />
                <div style={{ fontSize: 11.5, color: C.textMuted, marginTop: 4 }}>Pack loaded in {sim.load_seconds}s · sweep {sim.seconds}s · rule {sim.rule}</div></div>}
            </Panel>
            <Panel title="Run" icon={Cpu} collapsible={false}>
              <div style={{ display: 'grid', gap: 10 }}>
                {gates && <CheckList items={[...(gates.block || []), ...(gates.warn || [])]} empty="Ready to run" />}
                <Field label="Note (optional)"><input style={inputStyle} value={note} maxLength={400} onChange={e => setNote(e.target.value)} placeholder="what this run is for" /></Field>
                <div style={{ display: 'flex', gap: 8, justifyContent: 'flex-end' }}>
                  <Btn icon={FlaskConical} disabled={!gates?.ok || live || !mayRun} onClick={() => start(true)} tip={mayRun ? 'Compute and check everything; write only the session record' : NO_RUN}>Dry run</Btn>
                  <Btn kind="primary" icon={PlayCircle} disabled={!gates?.ok || live || !mayRun} onClick={() => start(false)} tip={mayRun ? 'Run and store a session (PARKED until reviewed)' : NO_RUN}>Run allocation</Btn>
                </div>
              </div>
            </Panel>
          </div>
        </div>
      )}

      {run && (
        <Panel title={`Session #${run.SESSION_ID}`} icon={Cpu} collapsible={false}
          right={<><StatusBadge s={run.STATUS} />{run.IS_DRY_RUN ? <Chip>dry run</Chip> : null}</>}>
          {live ? (
            <div style={{ display: 'grid', gap: 10 }}>
              <Progress pct={run.PROGRESS_PCT} text={pg.text} />
              {pg.total != null && (
                <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(140px, 1fr))', gap: 8 }}>
                  <Kpi k="This pass" v={`${n(pg.done)} / ${n(pg.total)}`} x={pg.phase === 'SIZE' ? 'size phase' : 'category phase'} />
                  <Kpi k="Bins aligned" v={n(pg.aligned)} tone="green" />
                  <Kpi k="Units aligned" v={n(pg.aligned_qty)} />
                  <Kpi k="Excess" v={n(pg.excess_qty)} x={pg.aligned_qty ? fmtPct((pg.excess_qty / pg.aligned_qty) * 100) : '—'} />
                  <Kpi k="Stores served" v={n(pg.stores_served)} x={`${pg.seconds ?? 0}s`} />
                </div>
              )}
              {mayRun && <div style={{ display: 'flex', gap: 8 }}>
                {run.STATUS === 'PAUSED'
                  ? <Btn icon={Play} onClick={() => control('resume')}>Resume</Btn>
                  : <Btn icon={Pause} onClick={() => control('pause')} tip="Wait at the next bin">Pause</Btn>}
                <Btn icon={Square} onClick={() => control('stop')} tip="Keep what is aligned (partial session: export only, never approved)">Stop</Btn>
                <Btn icon={XCircle} onClick={() => control('cancel')} tip="Throw the run away — nothing is written">Cancel</Btn>
              </div>}
            </div>
          ) : (
            <div style={{ display: 'grid', gap: 8 }}>
              {run.ERROR && <Banner tone="red" label={run.STATUS} text={run.ERROR} />}
              {!run.ERROR && (
                <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(150px, 1fr))', gap: 8 }}>
                  <Kpi k="Bins aligned" tone="green" v={n(run.BINS_ALIGNED)} x={run.BINS_TOTAL ? `of ${n(run.BINS_TOTAL)} · ${fmtPct((run.BINS_ALIGNED / run.BINS_TOTAL) * 100)}` : ''} />
                  <Kpi k="Units moved" v={n(run.QTY_ALIGNED)} />
                  <Kpi k="Excess" v={fmtPct(run.EXCESS_PCT)} x={`${n(run.QTY_EXCESS)} units`} />
                  <Kpi k="Stores served" v={n(run.STORES_SERVED)} />
                  <Kpi k="Balance checks" tone={run.CHECKS_PASSED ? 'green' : 'red'} v={run.CHECKS_PASSED ? 'all passed' : 'FAILED'} />
                </div>
              )}
              <div style={{ display: 'flex', gap: 8 }}>
                <Btn kind="primary" onClick={() => nav(`/bin2bin/sessions?id=${run.SESSION_ID}`)}>Open session</Btn>
                <Btn onClick={() => setSid(null)}>Close</Btn>
              </div>
            </div>
          )}
        </Panel>
      )}
    </div>
  )
}

function Sel({ label, v, on, opts }) {
  return <Field label={label}><select style={inputStyle} value={v} onChange={e => on(e.target.value)}>{opts.map(([k, l]) => <option key={k} value={k}>{l}</option>)}</select></Field>
}
function Num({ label, v, on }) {
  return <Field label={label}><input type="number" style={inputStyle} value={v} onChange={e => on(e.target.value)} /></Field>
}

/** Bars = bins aligned % per threshold; line = excess % (right axis). */
function SweepChart({ levels = [], chosen }) {
  const W = 520, H = 220, pl = 36, pr = 40, pt = 12, pb = 26
  const bw = (W - pl - pr) / Math.max(levels.length, 1)
  const maxEx = Math.max(10, ...levels.map(l => +l.excess_pct || 0))
  const y = v => pt + (H - pt - pb) * (1 - v / 100)
  const ye = v => pt + (H - pt - pb) * (1 - v / maxEx)
  return (
    <svg viewBox={`0 0 ${W} ${H}`} width="100%" role="img" aria-label="Threshold sweep">
      {[0, 25, 50, 75, 100].map(g => (
        <g key={g}><line x1={pl} x2={W - pr} y1={y(g)} y2={y(g)} stroke="#e2e8f0" />
          <text x={pl - 6} y={y(g) + 3} fontSize="9" textAnchor="end" fill="#94a3b8">{g}%</text></g>
      ))}
      {[0, maxEx / 2, maxEx].map(g => <text key={g} x={W - pr + 6} y={ye(g) + 3} fontSize="9" fill={C.amber}>{g.toFixed(0)}%</text>)}
      {levels.map((l, i) => {
        const x = pl + i * bw + 4, on = +l.threshold === +chosen
        return (
          <g key={l.threshold}>
            <rect x={x} y={y(l.aligned_pct)} width={bw - 8} height={y(0) - y(l.aligned_pct)} rx="3" fill={on ? C.primary : '#c7d2fe'}>
              <title>{`${l.threshold}%: ${l.aligned_pct}% of bins, excess ${l.excess_pct}%`}</title>
            </rect>
            <text x={x + (bw - 8) / 2} y={H - 9} fontSize="9.5" textAnchor="middle" fill={on ? C.primary : C.textSub} fontWeight={on ? 700 : 400}>{l.threshold}</text>
            <text x={x + (bw - 8) / 2} y={y(l.aligned_pct) - 3} fontSize="8.5" textAnchor="middle" fill={C.textSub}>{Math.round(l.aligned_pct)}</text>
          </g>
        )
      })}
      <polyline fill="none" stroke={C.amber} strokeWidth="2" points={levels.map((l, i) => `${pl + i * bw + bw / 2},${ye(+l.excess_pct || 0)}`).join(' ')} />
      {levels.map((l, i) => <circle key={l.threshold} cx={pl + i * bw + bw / 2} cy={ye(+l.excess_pct || 0)} r="2.6" fill={C.amber} />)}
    </svg>
  )
}
