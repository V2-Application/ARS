import { useCallback, useEffect, useMemo, useState } from 'react'
import { useNavigate, useSearchParams } from 'react-router-dom'
import { Store, PackageOpen, Target, ClipboardCheck, Eye, Hammer, PlayCircle, XCircle, Snowflake, Boxes, Lock,
  Database, Cpu } from 'lucide-react'
import toast from 'react-hot-toast'
import { bin2binAPI } from '@/services/api'
import useAuthStore from '@/store/authStore'
import { C } from '@/theme/colors'
import { Panel, Banner, Kpi, Btn, Chip, DataTable, OptionTiles, Modal, Sub, n, when, ago, errText, ExportPage } from '@/components/sz1/Sz1Ui'
import { BbaHeader, CheckList, Progress, useJobPoll, useStored, ChipPicker, Field, inputStyle, Toggle, fmtPct } from '@/components/bin2bin/BbaUi'

// BIN2BIN ALC — 1 · Prepare Inputs. Four steps, each with a Preview (writes
// nothing) and a Build:  A store list · B bin inventory · C requirement ·
// D validate & freeze (the input pack every run reads).
// "Prepare all" runs A → B → C → D with the forms as they are, and stops at
// the first blocking check. Spec: docs/BIN2BIN_ALC_BLUEPRINT.md §4, §15.3.

const SCOPE_DEFAULT = { rdcs: [], hubs: [], statuses: [], listings: [], active_only: true, zones: [], regions: [], states: [],
                        store_types: [], opened_before: '', opened_after: '', include: '', exclude: '' }
const INV_DEFAULT = { source: 'SAP_LQUA', rdcs: [], rdc_lgtyp: '', bin_types: '', qty_basis: 'VERME', min_qty: '', max_qty: 0, patterns_in: '',
                      patterns_out: '', bins_in: '', bins_out: '', cats_in: '', cats_out: '', seasons: '',
                      exclude_grt_picked: true, keep_unmapped: true }
const REQ_DEFAULT = { source: 'ARS_DEMAND', min_units: 1, multiplier_pct: 100 }

const TAB_LIST = [
  { key: 'A', label: 'A · Store list' }, { key: 'B', label: 'B · Bin inventory' },
  { key: 'C', label: 'C · Requirement' }, { key: 'D', label: 'D · Validate & freeze' },
]

const sleep = ms => new Promise(r => setTimeout(r, ms))
// Builds, freeze and cancel need Run on this page (Settings → Roles); previews only a login.
const NO_RUN = 'Needs the Run permission on BIN2BIN ALC › 1 · Prepare Inputs (Settings → Roles)'
const useMayBuild = () => useAuthStore(s => s.can('PAGE_BBA_PREPARE', 'RUN'))

export default function Bin2BinPreparePage() {
  return <ExportPage id="PAGE_BBA_PREPARE"><Bin2BinPreparePageBody /></ExportPage>
}

function Bin2BinPreparePageBody() {
  const nav = useNavigate()
  const [sp, setSp] = useSearchParams()
  const tab = ['A', 'B', 'C', 'D'].includes(sp.get('tab')) ? sp.get('tab') : 'A'
  const setTab = t => setSp({ tab: t }, { replace: true })
  const [ov, setOv] = useState(null)
  const [scopeP, setScopeP] = useStored('bba.prepare.scope', SCOPE_DEFAULT)
  const [invP, setInvP] = useStored('bba.prepare.inv', INV_DEFAULT)
  const [reqP, setReqP] = useStored('bba.prepare.req', REQ_DEFAULT)
  const [jobId, setJobId] = useState(null)
  const [all, setAll] = useState(null)
  const [nonce, setNonce] = useState(0)
  const mayBuild = useMayBuild()

  const load = useCallback(async () => {
    try { const { data: r } = await bin2binAPI.overview(); setOv(r.data) } catch (e) { toast.error(errText(e, 'Could not read the current inputs')) }
  }, [])
  useEffect(() => { load() }, [load, nonce])
  useEffect(() => {      // pick up a build that is already running (a reload, another tab)
    const r = ov?.running
    if (r && r.kind !== 'RUN' && r.kind !== 'PACK' && !jobId) setJobId(r.id)
  }, [ov])             // eslint-disable-line react-hooks/exhaustive-deps

  const job = useJobPoll(bin2binAPI.build, jobId, row => {
    if (row.STATUS === 'DONE') toast.success(`${row.KIND === 'INV' ? 'Bin inventory' : 'Requirement'} #${row.BUILD_ID} built`)
    else toast.error(`Build ${row.BUILD_ID} ${row.STATUS.toLowerCase()}: ${row.ERROR || row.PROGRESS || ''}`)
    setNonce(x => x + 1)
  }, r => r?.STATUS === 'RUNNING')

  const cur = ov?.current || {}
  const running = !!(job && job.STATUS === 'RUNNING') || !!all?.busy

  const waitBuild = async (id, label) => {
    for (;;) {
      await sleep(1500)
      const { data: r } = await bin2binAPI.build(id)
      const b = r.data
      setAll(a => ({ ...a, text: `${label}: ${b.PROGRESS || ''}`, pct: b.PROGRESS_PCT }))
      if (b.STATUS !== 'RUNNING') return b
    }
  }
  const prepareAll = async () => {
    setAll({ busy: true, step: 'A', text: 'A · Building the store list…', pct: 5 })
    try {
      const { data: a } = await bin2binAPI.scopeBuild(scopeParams(scopeP))
      if (a.data.status !== 'DONE') throw new Error(`Store list blocked: ${a.data.checks.filter(c => c.level === 'block').map(c => c.title).join('; ')}`)
      setAll({ busy: true, step: 'B', text: 'B · Building the bin inventory…', pct: 20 })
      const { data: b } = await bin2binAPI.invBuild(invParams(invP))
      const bb = await waitBuild(b.data.build_id, 'B · Bin inventory')
      if (bb.STATUS !== 'DONE') throw new Error(`Bin inventory ${bb.STATUS.toLowerCase()}: ${bb.ERROR || ''}`)
      setAll({ busy: true, step: 'C', text: 'C · Building the requirement…', pct: 55 })
      const { data: c } = await bin2binAPI.reqBuild(reqParams(reqP))
      const cc = await waitBuild(c.data.build_id, 'C · Requirement')
      if (cc.STATUS !== 'DONE') throw new Error(`Requirement ${cc.STATUS.toLowerCase()}: ${cc.ERROR || ''}`)
      setAll({ busy: true, step: 'D', text: 'D · Validating and freezing the pack…', pct: 85 })
      const { data: d } = await bin2binAPI.freeze()
      if (d.data.status !== 'DONE') throw new Error(`Pack blocked: ${d.data.checks.filter(x => x.level === 'block').map(x => x.title).join('; ')}`)
      setAll({ busy: false, done: true, text: `Pack #${d.data.pack_id} is ready — ${n(d.data.totals.bins)} bins · ${n(d.data.totals.stores)} stores · ${n(d.data.totals.req_mj)} units of requirement`, pct: 100 })
      toast.success(`Pack #${d.data.pack_id} ready`)
    } catch (e) {
      setAll({ busy: false, error: errText(e, 'Prepare all stopped') })
    } finally {
      setNonce(x => x + 1)
    }
  }

  const tabs = TAB_LIST.map(t => {
    const b = cur[{ A: 'SCOPE', B: 'INV', C: 'REQ', D: 'PACK' }[t.key]]
    const stale = t.key === 'D' && ov?.pack?.stale
    return { ...t, badge: b ? { text: `#${b.BUILD_ID}`, tone: stale ? 'amber' : 'green' } : { text: 'to do', tone: 'amber' } }
  })

  return (
    <div className="space-y-3" style={{ paddingBottom: 12 }}>
      <BbaHeader scoped current="prepare" title="1 · Prepare Inputs" tabs={tabs} tab={tab} onTab={setTab} onRefresh={() => setNonce(x => x + 1)}
        state={{ prepare: ov?.pack && !ov.pack.stale ? 'done' : 'warn' }}
        subtitle="Everything a run needs, generated in ARS — no workbook. Each build is checked before it becomes current; Validate & freeze locks the three into the pack a run reads."
        extra={<Btn kind="primary" icon={PlayCircle} busy={!!all?.busy} disabled={running || !mayBuild} onClick={prepareAll}
          tip={mayBuild ? 'Build A, B and C with the forms as they are, then validate and freeze. Stops at the first blocking check.' : NO_RUN}>Prepare all</Btn>} />

      {all && (
        <Panel collapsible={false}>
          {all.error ? <Banner tone="red" label="Stopped" text={all.error} action={<Btn onClick={() => setAll(null)}>Close</Btn>} />
            : all.done ? <Banner tone="green" label="Ready" text={all.text} action={<Btn kind="primary" icon={Cpu} onClick={() => nav('/bin2bin/run')}>Go to Run</Btn>} />
              : <Progress pct={all.pct} text={all.text} />}
        </Panel>
      )}
      {job && job.STATUS === 'RUNNING' && !all?.busy && (
        <Panel collapsible={false}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 12 }}>
            <div style={{ flex: 1 }}><Progress pct={job.PROGRESS_PCT} text={`${job.KIND === 'INV' ? 'Bin inventory' : 'Requirement'} #${job.BUILD_ID}: ${job.PROGRESS || 'running'}`} /></div>
            {mayBuild && <Btn icon={XCircle} onClick={() => bin2binAPI.cancelBuild(job.BUILD_ID).then(() => toast('Cancel requested'))} tip="Stop the build — nothing is saved">Cancel</Btn>}
          </div>
        </Panel>
      )}

      {tab === 'A' && <ScopeTab p={scopeP} setP={setScopeP} current={cur.SCOPE} busy={running} onBuilt={() => setNonce(x => x + 1)} />}
      {tab === 'B' && <InvTab p={invP} setP={setInvP} current={cur.INV} source={ov?.source} busy={running}
        onStart={id => setJobId(id)} lastJob={job?.KIND === 'INV' ? job : null} />}
      {tab === 'C' && <ReqTab p={reqP} setP={setReqP} current={cur.REQ} scope={cur.SCOPE} inv={cur.INV} busy={running}
        onStart={id => setJobId(id)} lastJob={job?.KIND === 'REQ' ? job : null} />}
      {tab === 'D' && <PackTab nonce={nonce} busy={running} onFrozen={() => setNonce(x => x + 1)} />}
    </div>
  )
}

// ── params the API takes ────────────────────────────────────────────────────
// only the options the API knows (a form remembered from an older version may carry others)
const SCOPE_KEYS = Object.keys(SCOPE_DEFAULT)
const scopeParams = p => ({ ...Object.fromEntries(SCOPE_KEYS.map(k => [k, p[k] ?? SCOPE_DEFAULT[k]])),
  opened_before: p.opened_before || null, opened_after: p.opened_after || null })
const INV_KEYS = Object.keys(INV_DEFAULT)
const invParams = p => ({ ...Object.fromEntries(INV_KEYS.map(k => [k, p[k] ?? INV_DEFAULT[k]])),
  rdc_lgtyp: p.rdc_lgtyp || null, bin_types: p.bin_types || null,
  min_qty: p.min_qty === '' || p.min_qty == null ? null : +p.min_qty, max_qty: +p.max_qty || 0 })
const reqParams = p => ({ source: p.source, min_units: +p.min_units || 1, multiplier_pct: +p.multiplier_pct || 100 })

function CurrentLine({ b, what, extra }) {
  if (!b) return <Banner tone="amber" label="Not built" text={`No ${what} yet. Preview the choices below, then Build.`} />
  return <Banner tone="green" label={`#${b.BUILD_ID}`} text={`Current ${what} — built ${ago(b.STARTED_AT)}${b.CREATED_BY ? ` by ${b.CREATED_BY}` : ''}${extra ? ` · ${extra}` : ''}`} />
}

const textArea = { ...inputStyle, minHeight: 54, resize: 'vertical', fontFamily: 'inherit' }

// ── A · store list ──────────────────────────────────────────────────────────
function ScopeTab({ p, setP, current, busy, onBuilt }) {
  const mayBuild = useMayBuild()
  const [opt, setOpt] = useState(null)
  const [pv, setPv] = useState(null)
  const [loading, setLoading] = useState(false)
  const set = (k, v) => setP(x => ({ ...x, [k]: v }))
  useEffect(() => { bin2binAPI.scopeOptions().then(({ data: r }) => setOpt(r.data)).catch(e => toast.error(errText(e, 'Options failed'))) }, [])
  const preview = async () => {
    setLoading(true)
    try { const { data: r } = await bin2binAPI.scopePreview(scopeParams(p)); setPv(r.data) }
    catch (e) { toast.error(errText(e, 'Preview failed')) } finally { setLoading(false) }
  }
  const build = async () => {
    setLoading(true)
    try {
      const { data: r } = await bin2binAPI.scopeBuild(scopeParams(p))
      r.success ? toast.success(r.message) : toast.error(r.message)
      setPv(null); onBuilt()
    } catch (e) { toast.error(errText(e, 'Build failed')) } finally { setLoading(false) }
  }
  const showCurrent = async () => {
    if (!current) return
    try { const { data: r } = await bin2binAPI.scopeStores(current.BUILD_ID); setPv({ rows: r.data, current: true, summary: current.TOTALS, checks: current.CHECKS || [] }) }
    catch (e) { toast.error(errText(e, 'Could not read the list')) }
  }
  return (
    <>
      <CurrentLine b={current} what="store list" extra={current?.TOTALS && `${n(current.TOTALS.stores_in)} stores in, ${n(current.TOTALS.stores_out)} left out`} />
      <div style={{ display: 'grid', gridTemplateColumns: 'minmax(280px, 380px) minmax(0, 1fr)', gap: 12, alignItems: 'start' }} className="bba-two">
        <Panel title="Which stores" icon={Store} collapseKey="bba-scope-filters"
          tip="Source: the shared view VW_MASTER_STORE — listed stores only (LISTING = 1 in Master_ALC_INPUT_ST_MASTER). Zone, region, status and close date come from the Snowflake store plant master (Get Data).">
          <div style={{ display: 'grid', gap: 12 }}>
            <Field label="RDC"><ChipPicker options={opt?.rdcs || []} value={p.rdcs || []} onChange={v => set('rdcs', v)} /></Field>
            {opt?.hubs?.length > 0 && <Field label="Hub" tip="HUB in the store master. A store whose hub is its own code is delivered direct.">
              <div style={{ maxHeight: 112, overflowY: 'auto', paddingRight: 4 }}>
                <ChipPicker options={opt.hubs} value={p.hubs || []} onChange={v => set('hubs', v)} />
              </div>
            </Field>}
            <Field label="Store status" tip="ST_STATUS in the store master (OLD / NEW / UPC)."><ChipPicker options={opt?.statuses || []} value={p.statuses || []} onChange={v => set('statuses', v)} /></Field>
            <Field label="Listing" tip="LISTING in the store master — 1 = the store is eligible for listing. VW_MASTER_STORE holds LISTING = 1 stores only.">
              <ChipPicker options={opt?.listings || []} value={p.listings || []} onChange={v => set('listings', v)} />
            </Field>
            <Toggle on={p.active_only} onChange={v => set('active_only', v)} label="Active stores only"
              tip="Leave out stores the plant master calls IN-ACT or CLOSED, or whose close date has passed (IS_ACTIVE = 0 in VW_MASTER_STORE). Unlisted stores are never in the list." />
            {opt?.zones?.length > 0 && <Field label="Zone"><ChipPicker options={opt.zones} value={p.zones} onChange={v => set('zones', v)} /></Field>}
            {opt?.regions?.length > 0 && <Field label="Region"><ChipPicker options={opt.regions} value={p.regions} onChange={v => set('regions', v)} /></Field>}
            {opt?.store_types?.length > 0 && <Field label="Store type"><ChipPicker options={opt.store_types} value={p.store_types} onChange={v => set('store_types', v)} /></Field>}
            <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 8 }}>
              <Field label="Opened after"><input type="date" style={inputStyle} value={p.opened_after || ''} onChange={e => set('opened_after', e.target.value)} /></Field>
              <Field label="Opened before"><input type="date" style={inputStyle} value={p.opened_before || ''} onChange={e => set('opened_before', e.target.value)} /></Field>
            </div>
            <Field label="Only these stores" tip="Paste store codes (any separator). Empty = no limit."><textarea style={textArea} value={p.include} onChange={e => set('include', e.target.value)} placeholder="HB05, HC02 …" /></Field>
            <Field label="Leave out these stores"><textarea style={textArea} value={p.exclude} onChange={e => set('exclude', e.target.value)} placeholder="HU40 …" /></Field>
            <div style={{ fontSize: 12, color: C.textMuted }}>No store priority: when a bin is allocated, the store that needs it most wins.</div>
            <div style={{ display: 'flex', gap: 8 }}>
              <Btn icon={Eye} busy={loading} onClick={preview} tip="Counts and rows — writes nothing">Preview</Btn>
              <Btn kind="primary" icon={Hammer} disabled={busy || loading || !mayBuild} onClick={build} tip={mayBuild ? 'Save this store list as the current one' : NO_RUN}>Build store list</Btn>
            </div>
          </div>
        </Panel>
        <Panel title={pv?.current ? `Store list #${current?.BUILD_ID}` : 'Preview'} icon={Eye} collapseKey="bba-scope-preview"
          right={current && !pv?.current && <Btn onClick={showCurrent}>Show current list</Btn>}>
          {!pv && <div style={{ fontSize: 12.5, color: C.textMuted }}>Preview to see which stores are in, which are left out and why.</div>}
          {pv && (
            <div style={{ display: 'grid', gap: 10 }}>
              {pv.summary && (
                <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6, alignItems: 'center' }}>
                  <Chip tone="green">{n(pv.summary.stores_in)} in</Chip><Chip>{n(pv.summary.stores_out)} left out</Chip>
                  {Object.entries(pv.summary.by_reason || {}).map(([k, v]) => <Chip key={k} tone="slate">{k} {n(v)}</Chip>)}
                  {Object.entries(pv.summary.by_rdc || {}).map(([k, v]) => <Chip key={k} tone="indigo">{k} {n(v)}</Chip>)}
                </div>
              )}
              <CheckList items={pv.checks || []} />
              <DataTable rows={(pv.rows || []).map(r => ({ ST_CD: r.ST_CD, ST_NM: r.ST_NM, RDC: r.RDC, HUB: r.HUB, ST_STATUS: r.ST_STATUS,
                LISTING: r.LISTING, ZONE: r.ZONE, REG: r.REG, OP_DT: r.OP_DT, INCLUDED: !!r.INCLUDED, EXCLUDE_REASON: r.EXCLUDE_REASON }))}
                maxHeight={460} exportName="BIN2BIN_store_list.csv" />
            </div>
          )}
        </Panel>
      </div>
    </>
  )
}

// ── B · bin inventory ───────────────────────────────────────────────────────
function InvTab({ p, setP, current, source, busy, onStart, lastJob }) {
  const mayBuild = useMayBuild()
  const [pv, setPv] = useState(null)
  const [loading, setLoading] = useState(false)
  const [built, setBuilt] = useState(null)
  const [bin, setBin] = useState(null)
  const set = (k, v) => setP(x => ({ ...x, [k]: v }))
  const lqua = source?.lqua
  const rdcs = useMemo(() => {
    const s = new Set()
    ;(p.source === 'GRT_BIN_MASTER' ? source?.grt?.by_rdc : lqua?.by_rdc_type)?.forEach(r => r.RDC && s.add(r.RDC))
    return [...s].sort()
  }, [p.source, source, lqua])

  const loadBuilt = useCallback(async () => {
    if (!current) { setBuilt(null); return }
    try { const { data: r } = await bin2binAPI.invBins(current.BUILD_ID, { top: 2000 }); setBuilt(r.data) } catch { setBuilt(null) }
  }, [current])
  useEffect(() => { loadBuilt() }, [loadBuilt])

  const preview = async () => {
    setLoading(true)
    try { const { data: r } = await bin2binAPI.invPreview(invParams(p)); setPv(r.data) }
    catch (e) { toast.error(errText(e, 'Preview failed')) } finally { setLoading(false) }
  }
  const build = async () => {
    try { const { data: r } = await bin2binAPI.invBuild(invParams(p)); toast.success(r.message); setPv(null); onStart(r.data.build_id) }
    catch (e) { toast.error(errText(e, 'Build failed')) }
  }
  const openBin = async code => {
    if (!current) return toast('Bin contents are shown for a built inventory')
    try { const { data: r } = await bin2binAPI.invBin(current.BUILD_ID, code); setBin(r.data) } catch (e) { toast.error(errText(e, 'Bin not found')) }
  }
  const failed = lastJob && lastJob.STATUS !== 'RUNNING' && lastJob.STATUS !== 'DONE' ? lastJob : null
  const view = pv || (current && { summary: current.TOTALS ? { totals: current.TOTALS } : null, checks: current.CHECKS || [], built: true })

  return (
    <>
      <CurrentLine b={current} what="bin inventory" extra={current?.TOTALS && `${n(current.TOTALS.BINS_IN)} bins · ${n(current.TOTALS.UNITS_IN)} units · ${current.SOURCE}`} />
      {failed && <Banner tone="red" label={failed.STATUS} text={`Build #${failed.BUILD_ID}: ${failed.ERROR || failed.PROGRESS}`} />}
      {failed?.CHECKS?.length > 0 && <Panel title={`Why build #${failed.BUILD_ID} did not save`} collapseKey="bba-inv-failed"><CheckList items={failed.CHECKS} /></Panel>}

      <Panel title="Where the bins come from" icon={Database} collapseKey="bba-inv-source">
        <OptionTiles value={p.source} onChange={v => set('source', v)} cols={2} options={[
          { key: 'SAP_LQUA', name: 'SAP LQUA (live)', icon: Snowflake,
            tag: lqua ? `${n(lqua.ROWS_N)} rows · data ${lqua.AGE_HRS != null ? `${(+lqua.AGE_HRS).toFixed(1)} h old` : 'age unknown'}${lqua.sample ? ' · sample only' : ''}${lqua.has_bin_type ? '' : ' · no bin type'}`
              : `${source?.lqua_table || 'SAP_LQUA_BBA'} not in Rep_Data yet`,
            help: 'SAP WM quants (Snowflake BRONZE.LQUA joined to LAGP for the bin type) pulled into Rep_Data, mapped to MAJ_CAT and size through the product master.' },
          { key: 'GRT_BIN_MASTER', name: 'GRT ALC Bin Master', icon: Boxes, tag: source?.grt ? `${n(source.grt.BINS)} bins · upload ${source.grt.UPLOAD_ID}` : 'not loaded',
            help: 'The Bin Master GRT ALC loaded from its workbook, as it is.' },
        ]} />
        {p.source === 'SAP_LQUA' && !lqua && (
          <div style={{ marginTop: 10 }}><Banner tone="amber" label="P0" text={`${source?.lqua_table || 'SAP_LQUA_BBA'} is not in Rep_Data yet. Set up the LQUA pull (SAP › Data Pulls, Snowflake source, BRONZE.LQUA joined to LAGP, daily 06:00 IST), or use GRT ALC's Bin Master meanwhile.`} /></div>
        )}
        {p.source === 'SAP_LQUA' && lqua && (lqua.sample || !lqua.has_bin_type || (lqua.AGE_HRS != null && lqua.AGE_HRS > 26)) && (
          <div style={{ marginTop: 10 }}><Banner tone="amber" label="LQUA" text={`${lqua.sample ? `The table holds only ${n(lqua.ROWS_N)} rows — a sample pull. ` : ''}${lqua.has_bin_type ? '' : 'It has no LPTYP (bin type), so GRT bins cannot be told from fresh ones. '}Data stamp ${when(lqua.PULLED_AT)} (${lqua.STAMP_KIND || '—'}).`} /></div>
        )}
      </Panel>

      <div style={{ display: 'grid', gridTemplateColumns: 'minmax(280px, 380px) minmax(0, 1fr)', gap: 12, alignItems: 'start' }}>
        <Panel title="Which bins" icon={PackageOpen} collapseKey="bba-inv-filters"
          tip="A bin moves whole, so every filter keeps or leaves out whole bins — never the articles inside one.">
          <div style={{ display: 'grid', gap: 12 }}>
            <Field label="RDC"><ChipPicker options={rdcs} value={p.rdcs} onChange={v => set('rdcs', v)} /></Field>
            {p.source === 'SAP_LQUA' && <>
              <Field label="Storage type per RDC" tip="RDC:LGTYP pairs. GRT bins are E01 at DH24 and E03 at DW01. Empty = the setting INV_RDC_LGTYP.">
                <input style={inputStyle} value={p.rdc_lgtyp} onChange={e => set('rdc_lgtyp', e.target.value)} placeholder="DH24:E01, DW01:E03" /></Field>
              <Field label="Bin types (LAGP.LPTYP)" tip="G1 = processed GRT. E01/E03 also hold ~200k fresh (F1) bins — leave them out. * = any. Empty = the setting INV_BIN_TYPE_LIST.">
                <input style={inputStyle} value={p.bin_types} onChange={e => set('bin_types', e.target.value)} placeholder="G1" /></Field>
              <Field label="Bin qty from">
                <OptionTiles value={p.qty_basis} onChange={v => set('qty_basis', v)} cols={2} options={[
                  { key: 'VERME', name: 'Available', tag: 'VERME', help: 'What can be picked now.' },
                  { key: 'GESME', name: 'Total', tag: 'GESME', help: 'Including held / blocked stock.' }]} />
              </Field>
            </>}
            <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 8 }}>
              <Field label="Smallest bin" tip="Units. Empty = the setting MIN_BIN_QTY."><input type="number" style={inputStyle} value={p.min_qty} onChange={e => set('min_qty', e.target.value)} /></Field>
              <Field label="Largest bin" tip="0 = no limit."><input type="number" style={inputStyle} value={p.max_qty} onChange={e => set('max_qty', e.target.value)} /></Field>
            </div>
            <Field label="Bin patterns to keep" tip="Comma-separated; % is a wildcard (A2-%). A bare word matches anywhere."><input style={inputStyle} value={p.patterns_in} onChange={e => set('patterns_in', e.target.value)} placeholder="A2-%, D4-%" /></Field>
            <Field label="Bin patterns to leave out"><input style={inputStyle} value={p.patterns_out} onChange={e => set('patterns_out', e.target.value)} /></Field>
            <Field label="Only these bins (paste)"><textarea style={textArea} value={p.bins_in} onChange={e => set('bins_in', e.target.value)} placeholder="DH24-A2-0101-B1 …" /></Field>
            <Field label="Leave out these bins (paste)"><textarea style={textArea} value={p.bins_out} onChange={e => set('bins_out', e.target.value)} /></Field>
            <Field label="Keep bins holding any of these categories"><input style={inputStyle} value={p.cats_in} onChange={e => set('cats_in', e.target.value)} placeholder="M_TEES_HS, LW_LEGGING" /></Field>
            <Field label="Leave out bins holding any of these categories"><input style={inputStyle} value={p.cats_out} onChange={e => set('cats_out', e.target.value)} /></Field>
            <Field label="Keep bins holding these seasons"><input style={inputStyle} value={p.seasons} onChange={e => set('seasons', e.target.value)} placeholder="A, W" /></Field>
            <Toggle on={p.exclude_grt_picked} onChange={v => set('exclude_grt_picked', v)} label="Skip bins GRT ALC’s latest session picked"
              tip="So the same stock is not sent twice by the two modules." />
            <Toggle on={p.keep_unmapped} onChange={v => set('keep_unmapped', v)} label="Keep bins with unmapped articles"
              tip="Unmapped articles travel with their bin and count in its total, but match no requirement. Off = leave such bins out." />
            <div style={{ fontSize: 11.5, color: C.textSub, display: 'flex', gap: 6, alignItems: 'center' }}><Lock size={12} /> Bins held by approved BIN2BIN sessions are always skipped.</div>
            <div style={{ display: 'flex', gap: 8 }}>
              <Btn icon={Eye} busy={loading} onClick={preview} tip="The bins these choices give — temp tables only, writes nothing">Preview</Btn>
              <Btn kind="primary" icon={Hammer} disabled={busy || loading || !mayBuild} onClick={build} tip={mayBuild ? 'Build the bin inventory (background job)' : NO_RUN}>Build inventory</Btn>
            </div>
          </div>
        </Panel>

        <div className="space-y-3">
          {view && <InvResult view={view} />}
          <Panel title={pv ? 'Bins (preview)' : current ? `Bins in inventory #${current.BUILD_ID}` : 'Bins'} icon={Boxes} collapseKey="bba-inv-bins"
            tip="Click a bin to see what is inside (built inventories).">
            <DataTable maxHeight={420} exportName="BIN2BIN_bins.csv" empty="Preview or build to see the bins."
              rows={(pv ? pv.bins : built || []).map(b => ({ BIN: b.BIN, BIN_RDC: b.BIN_RDC, LGTYP: b.LGTYP, LPTYP: b.LPTYP, ROWS_N: b.ROWS_N, KEYS_MJ: b.KEYS_MJ,
                QTY: b.QTY, QTY_UNMAPPED: b.QTY_UNMAPPED, TOP_MAJ_CAT: b.TOP_MAJ_CAT, INCLUDED: !!b.INCLUDED, EXCLUDE_REASON: b.EXCLUDE_REASON }))}
              onRow={r => openBin(r.BIN)} />
          </Panel>
        </div>
      </div>

      <Modal open={!!bin} onClose={() => setBin(null)} title={bin ? `Bin ${bin.bin.BIN}` : ''} icon={Boxes} width={900}>
        {bin && <>
          <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', marginBottom: 10 }}>
            <Chip tone="indigo">{bin.bin.BIN_RDC}</Chip><Chip>{n(bin.bin.QTY)} units</Chip><Chip>{bin.bin.KEYS_MJ} categories</Chip>
            {bin.bin.INCLUDED ? <Chip tone="green">included</Chip> : <Chip tone="amber">left out · {bin.bin.EXCLUDE_REASON}</Chip>}
          </div>
          <DataTable rows={bin.rows} maxHeight={420} exportName={`BIN2BIN_bin_${bin.bin.BIN}.csv`} />
        </>}
      </Modal>
    </>
  )
}

function InvResult({ view }) {
  const t = view.summary?.totals || {}
  return (
    <Panel title={view.built ? 'Current inventory' : 'Preview — nothing written'} icon={Eye} collapseKey="bba-inv-result">
      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(140px, 1fr))', gap: 8, marginBottom: 10 }}>
        <Kpi k="Bins in" v={n(t.BINS_IN)} x={`${n((t.BINS || 0) - (t.BINS_IN || 0))} left out`} tone="indigo" />
        <Kpi k="Units in" v={n(t.UNITS_IN)} x={`avg ${n(t.AVG_UNITS)} per bin · max ${n(t.MAX_UNITS)}`} />
        <Kpi k="Categories" v={n(t.CATEGORIES_IN)} x={`avg ${(+t.AVG_CATS || 0).toFixed(1)} per bin`} />
        <Kpi k="Unmapped" v={n(t.UNITS_UNMAPPED_IN)} x={`${n(t.ARTICLES_UNMAPPED)} articles`} tone={t.ARTICLES_UNMAPPED ? 'amber' : 'slate'} />
      </div>
      <CheckList items={view.checks || []} />
      {view.summary?.by_reason?.length > 0 && <div style={{ marginTop: 10 }}><Sub>Left out, by reason</Sub><DataTable rows={view.summary.by_reason} maxHeight={200} toolbar={false} /></div>}
      {view.summary?.by_category?.length > 0 && <div style={{ marginTop: 10 }}><Sub>Biggest categories in the bins</Sub><DataTable rows={view.summary.by_category} maxHeight={220} exportName="BIN2BIN_bins_by_category.csv" /></div>}
    </Panel>
  )
}

// ── C · requirement ─────────────────────────────────────────────────────────
function ReqTab({ p, setP, current, scope, inv, busy, onStart, lastJob }) {
  const mayBuild = useMayBuild()
  const [pv, setPv] = useState(null)
  const [loading, setLoading] = useState(false)
  const [level, setLevel] = useState('MJ')
  const [rows, setRows] = useState(null)
  const set = (k, v) => setP(x => ({ ...x, [k]: v }))
  const chainOk = current && scope && inv && current.SCOPE_ID === scope.BUILD_ID && current.INV_ID === inv.BUILD_ID

  useEffect(() => {
    if (!current) { setRows(null); return }
    bin2binAPI.reqRows(current.BUILD_ID, { level, top: 2000 }).then(({ data: r }) => setRows(r.data)).catch(() => setRows(null))
  }, [current, level])

  const preview = async () => {
    setLoading(true)
    try { const { data: r } = await bin2binAPI.reqPreview(reqParams(p)); setPv(r.data) }
    catch (e) { toast.error(errText(e, 'Preview failed')) } finally { setLoading(false) }
  }
  const build = async () => {
    try { const { data: r } = await bin2binAPI.reqBuild(reqParams(p)); toast.success(r.message); setPv(null); onStart(r.data.build_id) }
    catch (e) { toast.error(errText(e, 'Build failed')) }
  }
  const failed = lastJob && !['RUNNING', 'DONE'].includes(lastJob.STATUS) ? lastJob : null
  const t = (pv?.summary || (current && { totals: current.TOTALS }))?.totals || {}
  return (
    <>
      <CurrentLine b={current} what="requirement" extra={current && (chainOk ? `for store list #${current.SCOPE_ID} and inventory #${current.INV_ID}` : 'built for an older store list or inventory — build again')} />
      {failed && <Banner tone="red" label={failed.STATUS} text={`Build #${failed.BUILD_ID}: ${failed.ERROR || failed.PROGRESS}`} />}
      <Panel title="How the requirement is worked out" icon={Target} collapseKey="bba-req-form"
        tip="Built for the CURRENT store list (A) and bin inventory (B): only the stores in the list, only the categories and sizes the bins hold.">
        <div style={{ display: 'grid', gap: 12 }}>
          <OptionTiles value={p.source} onChange={v => set('source', v)} cols={2} options={[
            { key: 'ARS_DEMAND', name: 'ARS demand (live grid)', tag: 'the 1SZ ALC Step 2 formula, run now', help: 'REQ = max(MBQ − stock, 0), MBQ = round(DISP + SAL_PD × ALC_D), split by size with the Listing level-2 size ladder. Stock includes open Pend ALC.' },
            { key: 'SZ1_BUILD', name: 'Latest 1SZ Step 2 build', tag: 'fast · only 1SZ’s stores and sizes', help: 'Reuses ARS_SZ1_ST_MJ_SZ_REQ_BASE as 1SZ last built it.' },
          ]} />
          <div style={{ display: 'flex', flexWrap: 'wrap', gap: 12, alignItems: 'flex-end' }}>
            <Field label="Smallest requirement row" width={180}><input type="number" style={inputStyle} value={p.min_units} onChange={e => set('min_units', e.target.value)} /></Field>
            <Field label="Requirement × %" tip="100 = as computed. Above 100 deliberately asks for more." width={160}><input type="number" style={inputStyle} value={p.multiplier_pct} onChange={e => set('multiplier_pct', e.target.value)} /></Field>
            <div style={{ fontSize: 12, color: C.textSub }}>Uses store list {scope ? `#${scope.BUILD_ID}` : '—'} and inventory {inv ? `#${inv.BUILD_ID}` : '—'}.</div>
            <div style={{ display: 'flex', gap: 8, marginLeft: 'auto' }}>
              <Btn icon={Eye} busy={loading} disabled={!scope || !inv} onClick={preview} tip="Counts on temp tables — writes nothing">Preview</Btn>
              <Btn kind="primary" icon={Hammer} disabled={busy || loading || !scope || !inv || !mayBuild} onClick={build} tip={mayBuild ? 'Build the requirement (background job)' : NO_RUN}>Build requirement</Btn>
            </div>
          </div>
        </div>
      </Panel>
      {(pv || current) && (
        <Panel title={pv ? 'Preview — nothing written' : `Requirement #${current.BUILD_ID}`} icon={Eye} collapseKey="bba-req-result">
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(150px, 1fr))', gap: 8, marginBottom: 10 }}>
            <Kpi k="Stores needing stock" v={n(t.STORES_WITH_REQ)} x={`of ${n(t.STORES)} in the list`} tone="indigo" />
            <Kpi k="Requirement · MAJ_CAT" v={n(t.REQ_MJ)} x={`${n(t.ROWS_MJ)} store × category rows`} />
            <Kpi k="Requirement · size" v={n(t.REQ_SZ)} x={`${n(t.ROWS_SZ)} rows`} />
            <Kpi k="Keys from the bins" v={n(t.KEYS_MJ)} x={`${n(t.KEYS_SZ)} category × size`} />
          </div>
          <CheckList items={pv ? pv.checks : current?.CHECKS || []} />
          {pv?.summary?.by_category?.length > 0 && <div style={{ marginTop: 10 }}><Sub>Biggest requirement by category</Sub><DataTable rows={pv.summary.by_category} maxHeight={220} exportName="BIN2BIN_req_by_category.csv" /></div>}
          <div style={{ marginTop: 10 }}>
            {pv ? <><Sub>Rows (first 300, biggest size requirement first)</Sub><DataTable rows={pv.rows} maxHeight={380} exportName="BIN2BIN_req_preview.csv" /></>
              : <>
                <div style={{ display: 'flex', gap: 8, alignItems: 'center', marginBottom: 6 }}>
                  <Sub>Rows</Sub>
                  <OptionTiles value={level} onChange={setLevel} cols={2} options={[{ key: 'MJ', name: 'Store × MAJ_CAT' }, { key: 'SZ', name: 'Store × MAJ_CAT × size' }]} />
                </div>
                <DataTable rows={rows || []} maxHeight={380} exportName={`BIN2BIN_req_${level}.csv`} />
              </>}
          </div>
        </Panel>
      )}
    </>
  )
}

// ── D · validate & freeze ───────────────────────────────────────────────────
function PackTab({ nonce, busy, onFrozen }) {
  const nav = useNavigate()
  const mayBuild = useMayBuild()
  const [cand, setCand] = useState(null)
  const [loading, setLoading] = useState(false)
  const [frozen, setFrozen] = useState(null)
  const load = useCallback(async () => {
    setLoading(true)
    try { const { data: r } = await bin2binAPI.packCandidate(); setCand(r.data) }
    catch (e) { toast.error(errText(e, 'Checks failed')) } finally { setLoading(false) }
  }, [])
  useEffect(() => { load() }, [load, nonce])
  const freeze = async () => {
    setLoading(true)
    try {
      const { data: r } = await bin2binAPI.freeze()
      setFrozen(r.data)
      r.success ? toast.success(r.message) : toast.error(r.message)
      onFrozen()
    } catch (e) { toast.error(errText(e, 'Freeze failed')) } finally { setLoading(false) }
  }
  if (!cand) return <Panel><div style={{ fontSize: 12.5, color: C.textMuted }}>{loading ? 'Checking the inputs…' : 'No data'}</div></Panel>
  if (!cand.ready && cand.missing?.length) {
    return <Banner tone="amber" label="Not yet" text={`Build the ${cand.missing.join(', ')} first.`} />
  }
  const ceilRows = (cand.ceiling?.SAME?.levels || []).map((x, i) => ({
    THRESHOLD: x.threshold, OWN_RDC_BINS: x.bins, OWN_RDC_PCT: x.pct,
    ANY_RDC_BINS: cand.ceiling?.ANY?.levels?.[i]?.bins, ANY_RDC_PCT: cand.ceiling?.ANY?.levels?.[i]?.pct }))
  const t = cand.totals || {}
  return (
    <>
      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(160px, 1fr))', gap: 10 }}>
        <Kpi k="Store list" v={`#${cand.builds?.scope?.BUILD_ID}`} x={`${n(t.stores)} stores`} />
        <Kpi k="Bin inventory" v={`#${cand.builds?.inv?.BUILD_ID}`} x={`${n(t.bins)} bins · ${n(t.units)} units`} />
        <Kpi k="Requirement" v={`#${cand.builds?.req?.BUILD_ID}`} x={`${n(t.req_mj)} units (MAJ_CAT)`} />
        <Kpi k="Keys" v={n(t.keys_mj)} x={`${n(t.keys_sz)} category × size`} />
      </div>
      <Panel title="Checks" icon={ClipboardCheck} collapseKey="bba-pack-checks" right={<Btn onClick={load} busy={loading}>Check again</Btn>}>
        <CheckList items={cand.checks || []} />
      </Panel>
      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(min(420px, 100%), 1fr))', gap: 12, alignItems: 'start' }}>
        <Panel title="Best case — before any competition" icon={Target} collapseKey="bba-pack-ceiling"
          tip="For each bin, the best eligibility any store could give it if each bin had every requirement to itself. A run always aligns fewer: stores compete for the same requirement.">
          <DataTable rows={ceilRows} maxHeight={300} toolbar={false} />
          <div style={{ fontSize: 11.5, color: C.textSub, marginTop: 6 }}>Bins (and % of bins) that could find a store at each threshold, own RDC only vs any RDC.</div>
        </Panel>
        <Panel title="Coverage by category" icon={PackageOpen} collapseKey="bba-pack-coverage"
          tip="Units in bins against the listed stores’ requirement, per MAJ_CAT (60 biggest).">
          <DataTable maxHeight={300} exportName="BIN2BIN_coverage.csv"
            rows={(cand.coverage || []).map(r => ({ ...r, COVER: r.REQ_MJ ? fmtPct((r.UNITS / r.REQ_MJ) * 100) : 'no requirement' }))} />
        </Panel>
      </div>
      {frozen && (frozen.status === 'DONE'
        ? <Banner tone="green" label={`Pack #${frozen.pack_id}`} text={`Ready — ${n(frozen.totals.bins)} bins · ${n(frozen.totals.stores)} stores. Runs read only this pack.`}
            action={<Btn kind="primary" icon={Cpu} onClick={() => nav('/bin2bin/run')}>Go to Run</Btn>} />
        : <Banner tone="red" label="Blocked" text={frozen.checks.filter(c => c.level === 'block').map(c => c.title).join('; ')} />)}
      <Banner tone={cand.ready ? 'blue' : 'red'} label={cand.ready ? 'Freeze' : 'Blocked'}
        text={cand.ready ? 'Lock these three builds into an input pack. A run reads only a pack, so its inputs can never change under it.'
          : 'Fix the blocking checks above, then freeze.'}
        action={<Btn kind="primary" icon={Lock} disabled={!cand.ready || busy || loading || !mayBuild} busy={loading} onClick={freeze} tip={mayBuild ? undefined : NO_RUN}>Freeze pack</Btn>} />
    </>
  )
}
