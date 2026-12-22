import { useCallback, useEffect, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { Boxes, Store, PackageOpen, Target, Activity, Layers, Cpu, AlertTriangle, Database, Wrench, ClipboardCheck } from 'lucide-react'
import toast from 'react-hot-toast'
import { bin2binAPI } from '@/services/api'
import useAuthStore from '@/store/authStore'
import { C } from '@/theme/colors'
import { Panel, Banner, Kpi, Btn, Chip, DataTable, Skeleton, n, when, ago, errText } from '@/components/sz1/Sz1Ui'
import { BbaHeader, StatusBadge, RULE_WORDS, STRATEGY_WORDS, LEVEL_WORDS, fmtPct } from '@/components/bin2bin/BbaUi'

// BIN2BIN ALC — Overview: the current inputs (A store list, B bin inventory,
// C requirement, D pack), what needs attention, where the stock comes from,
// and the latest sessions. Read only. Spec: docs/BIN2BIN_ALC_BLUEPRINT.md §15.2.

const INPUTS = [
  { k: 'SCOPE', name: 'A · Store list', tab: 'A', icon: Store, total: t => t && `${n(t.stores_in)} stores` },
  { k: 'INV', name: 'B · Bin inventory', tab: 'B', icon: PackageOpen, total: t => t && `${n(t.BINS_IN)} bins · ${n(t.UNITS_IN)} units` },
  { k: 'REQ', name: 'C · Requirement', tab: 'C', icon: Target, total: t => t && `${n(t.REQ_MJ)} units for ${n(t.STORES_WITH_REQ)} stores` },
]

export default function Bin2BinOverviewPage() {
  const nav = useNavigate()
  const mayRepair = useAuthStore(s => s.can('PAGE_BBA_SETTINGS', 'EDIT'))     // repair tables = Settings › Edit
  const [d, setD] = useState(null)
  const [busy, setBusy] = useState(false)

  const load = useCallback(async () => {
    try { const { data: r } = await bin2binAPI.overview(); setD(r.data) }
    catch (e) { toast.error(errText(e, 'Overview failed')) }
  }, [])
  useEffect(() => { load() }, [load])

  const repair = async () => {
    setBusy(true)
    try { const { data: r } = await bin2binAPI.repairTables(); toast.success(r.message); load() }
    catch (e) { toast.error(errText(e, 'Repair failed')) } finally { setBusy(false) }
  }

  const cur = d?.current || {}
  const pack = d?.pack
  const last = d?.sessions?.[0]
  const lqua = d?.source?.lqua
  const state = {
    prepare: cur.SCOPE && cur.INV && cur.REQ ? (pack && !pack.stale ? 'done' : 'warn') : 'todo',
    run: d?.running?.kind === 'RUN' ? 'running' : last ? 'done' : 'todo',
    sessions: last ? 'done' : 'todo',
  }

  return (
    <div className="space-y-3" style={{ paddingBottom: 12 }}>
      <BbaHeader current="overview" title="Overview" state={state} onRefresh={load}
        subtitle="Move whole warehouse bins to the stores whose open requirement they fit best. Every input is generated in ARS: store list, bin inventory (SAP LQUA) and requirement (the grid)."
        extra={<Btn kind="primary" icon={Layers} onClick={() => nav('/bin2bin/prepare')} tip="Open Prepare Inputs">Prepare inputs</Btn>} />

      {!d && <Panel><Skeleton h={90} /></Panel>}

      {d && !d.tables_ready && (
        <Banner tone="blue" label="First use" text="The module’s ARS_BBA_* tables are created the first time an input is built (or with Repair tables). Nothing has been written yet."
          action={mayRepair && <Btn icon={Wrench} busy={busy} onClick={repair} tip="Run 042_bba_module.sql now — creates only what is missing">Create tables</Btn>} />
      )}
      {d?.running && (
        <Banner tone="blue" label="Running" text={`${d.running.kind === 'RUN' ? 'Session' : 'Build'} ${d.running.id} is running.`}
          action={<Btn onClick={() => nav(d.running.kind === 'RUN' ? '/bin2bin/run' : '/bin2bin/prepare')}>Open</Btn>} />
      )}

      {d && (
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(170px, 1fr))', gap: 10 }}>
          <Kpi k="Bins ready" icon={Boxes} tone="indigo" v={n(cur.INV?.TOTALS?.BINS_IN)} x={cur.INV ? `inventory #${cur.INV.BUILD_ID} · ${cur.INV.SOURCE}` : 'not built yet'} />
          <Kpi k="Units in bins" icon={PackageOpen} v={n(cur.INV?.TOTALS?.UNITS_IN)} x={cur.INV ? `${n(cur.INV.TOTALS?.CATEGORIES_IN)} categories` : '—'} />
          <Kpi k="Stores in list" icon={Store} v={n(cur.SCOPE?.TOTALS?.stores_in)} x={cur.SCOPE ? `${n(cur.SCOPE.TOTALS?.stores_out)} left out` : 'not built yet'} />
          <Kpi k="Requirement (MAJ_CAT)" icon={Target} v={n(cur.REQ?.TOTALS?.REQ_MJ)} x={cur.REQ ? `${n(cur.REQ.TOTALS?.STORES_WITH_REQ)} stores need stock` : 'not built yet'} />
          <Kpi k={last ? `Last session #${last.SESSION_ID}` : 'Last session'} icon={Activity} tone={last ? 'green' : 'slate'}
            v={last?.ALIGNED_PCT != null ? fmtPct(last.ALIGNED_PCT) : '—'} x={last ? `bins aligned · excess ${fmtPct(last.EXCESS_PCT)}` : 'no run yet'} />
        </div>
      )}

      {d && (
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(min(420px, 100%), 1fr))', gap: 12, alignItems: 'start' }}>
          <Panel title="Inputs" icon={Layers} collapseKey="bba-inputs" tip="The current build of each input — the ones the next pack will freeze.">
            <div style={{ display: 'grid', gap: 8 }}>
              {INPUTS.map(i => {
                const b = cur[i.k]
                const Icon = i.icon
                return (
                  <div key={i.k} style={{ display: 'flex', alignItems: 'center', gap: 10, border: `1px solid ${C.cardBorder}`, borderRadius: 10, padding: '8px 10px' }}>
                    <span style={{ width: 28, height: 28, borderRadius: 8, background: C.primaryLt, color: C.primary, display: 'grid', placeItems: 'center' }}><Icon size={15} /></span>
                    <div style={{ minWidth: 0, flex: 1 }}>
                      <div style={{ fontSize: 12.5, fontWeight: 700 }}>{i.name} {b && <span style={{ color: C.textMuted, fontWeight: 600 }}>#{b.BUILD_ID}</span>}</div>
                      <div style={{ fontSize: 11.5, color: C.textSub }}>{b ? `${i.total(b.TOTALS) || ''} · built ${ago(b.STARTED_AT)}${b.CREATED_BY ? ` by ${b.CREATED_BY}` : ''}` : 'not built yet'}</div>
                    </div>
                    {b ? <Chip tone="green">current</Chip> : <Chip tone="amber">to do</Chip>}
                    <Btn onClick={() => nav(`/bin2bin/prepare?tab=${i.tab}`)} tip={`Open ${i.name}`}>Open</Btn>
                  </div>
                )
              })}
              <div style={{ display: 'flex', alignItems: 'center', gap: 10, border: `1px solid ${pack && !pack.stale ? C.greenBd : C.cardBorder}`,
                            background: pack && !pack.stale ? '#f6fef9' : '#fff', borderRadius: 10, padding: '8px 10px' }}>
                <span style={{ width: 28, height: 28, borderRadius: 8, background: C.greenBg, color: C.green, display: 'grid', placeItems: 'center' }}><ClipboardCheck size={15} /></span>
                <div style={{ minWidth: 0, flex: 1 }}>
                  <div style={{ fontSize: 12.5, fontWeight: 700 }}>D · Input pack {pack && <span style={{ color: C.textMuted }}>#{pack.BUILD_ID}</span>}</div>
                  <div style={{ fontSize: 11.5, color: C.textSub }}>
                    {pack ? (pack.stale ? `out of date: ${pack.stale_reasons.join('; ')}` : `${n(pack.SUMMARY?.totals?.bins)} bins · ${n(pack.SUMMARY?.totals?.stores)} stores · frozen ${ago(pack.STARTED_AT)}`)
                      : 'not frozen yet'}
                  </div>
                </div>
                {pack ? <Chip tone={pack.stale ? 'amber' : 'green'}>{pack.stale ? 'stale' : 'ready'}</Chip> : <Chip tone="amber">to do</Chip>}
                <Btn onClick={() => nav(pack && !pack.stale ? '/bin2bin/run' : '/bin2bin/prepare?tab=D')}>{pack && !pack.stale ? 'Run' : 'Open'}</Btn>
              </div>
            </div>
          </Panel>

          <Panel title="Needs attention" icon={AlertTriangle} collapseKey="bba-attention"
            right={<Chip tone={(d.attention || []).length ? 'amber' : 'green'}>{(d.attention || []).length}</Chip>}>
            {!(d.attention || []).length && <div style={{ fontSize: 12.5, color: C.green, fontWeight: 600 }}>Nothing needs attention.</div>}
            <div style={{ display: 'grid', gap: 6 }}>
              {(d.attention || []).map((a, i) => (
                <div key={i} style={{ display: 'flex', gap: 8, alignItems: 'flex-start', fontSize: 12.5, lineHeight: 1.5,
                                      borderBottom: `1px solid #f1f5f9`, paddingBottom: 6 }}>
                  <Chip tone={a.level === 'block' ? 'red' : a.level === 'warn' ? 'amber' : 'blue'}>{a.level}</Chip>
                  <span style={{ flex: 1 }}>{a.text}</span>
                  <Btn onClick={() => nav(a.where === 'sessions' ? '/bin2bin/sessions' : `/bin2bin/prepare?tab=${{ inventory: 'B', requirement: 'C', validate: 'D' }[a.where] || 'A'}`)}>Open</Btn>
                </div>
              ))}
            </div>
          </Panel>
        </div>
      )}

      {d && (
        <Panel title="Where the bin stock comes from" icon={Database} collapseKey="bba-source"
          tip="BIN2BIN reads SAP LQUA (WM quants) from Rep_Data; the pull itself is set up in SAP › Data Pulls or Get Data. GRT ALC’s loaded Bin Master can be used instead.">
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(min(380px, 100%), 1fr))', gap: 12 }}>
            <div>
              <div style={{ fontSize: 12.5, fontWeight: 700, marginBottom: 6 }}>SAP LQUA · {d.settings?.INV_LQUA_TABLE}</div>
              {!lqua && <div style={{ fontSize: 12, color: C.textMuted }}>Table not in Rep_Data yet.</div>}
              {lqua && (
                <>
                  <div style={{ fontSize: 12, color: C.textSub, marginBottom: 6 }}>
                    {n(lqua.ROWS_N)} quants · pulled {when(lqua.PULLED_AT)} ({lqua.AGE_HRS != null ? `${(+lqua.AGE_HRS).toFixed(1)} h ago` : '—'}){lqua.RUN_ID ? ` · run ${lqua.RUN_ID}` : ''}
                    {lqua.sample && <> · <b style={{ color: C.amber }}>looks like a sample pull</b></>}
                  </div>
                  <DataTable rows={lqua.by_rdc_type || []} maxHeight={180} exportName="BIN2BIN_lqua_by_rdc_type.csv" exportPage="PAGE_BBA_PREPARE" />
                </>
              )}
            </div>
            <div>
              <div style={{ fontSize: 12.5, fontWeight: 700, marginBottom: 6 }}>GRT ALC Bin Master</div>
              {d.source?.grt ? (
                <>
                  <div style={{ fontSize: 12, color: C.textSub, marginBottom: 6 }}>{n(d.source.grt.BINS)} bins · {n(d.source.grt.UNITS)} units · upload {d.source.grt.UPLOAD_ID}</div>
                  <DataTable rows={d.source.grt.by_rdc || []} maxHeight={180} exportName="BIN2BIN_grt_bins_by_rdc.csv" exportPage="PAGE_BBA_PREPARE" />
                </>
              ) : <div style={{ fontSize: 12, color: C.textMuted }}>Not loaded.</div>}
            </div>
          </div>
        </Panel>
      )}

      {d && (
        <Panel title="Recent sessions" icon={Cpu} collapseKey="bba-recent"
          right={<Btn onClick={() => nav('/bin2bin/sessions')}>All sessions</Btn>}>
          <DataTable exportName="BIN2BIN_recent_sessions.csv" exportPage="PAGE_BBA_SESSIONS" maxHeight={300} empty="No session yet — prepare the inputs, then run."
            rows={(d.sessions || []).map(s => ({
              SESSION_ID: s.SESSION_ID, WHEN: when(s.CREATED_AT), STATUS: s.IS_DRY_RUN ? 'DRY RUN' : s.STATUS,
              RULE: RULE_WORDS[s.WAREHOUSE_RULE] || s.WAREHOUSE_RULE, STRATEGY: STRATEGY_WORDS[s.STRATEGY] || s.STRATEGY,
              LEVEL: LEVEL_WORDS[s.ALLOC_LEVEL] || s.ALLOC_LEVEL,
              THRESHOLD: s.THRESHOLD_PATTERN === 'CASCADING' ? `${s.THRESHOLD_START}→${s.THRESHOLD_MIN}` : s.THRESHOLD_START,
              BINS_ALIGNED: s.BINS_ALIGNED, ALIGNED_PCT: s.ALIGNED_PCT, EXCESS_PCT: s.EXCESS_PCT, STORES_SERVED: s.STORES_SERVED, BY: s.CREATED_BY,
            }))}
            onRow={r => nav(`/bin2bin/sessions?id=${r.SESSION_ID}`)} />
          {last && <div style={{ marginTop: 8, fontSize: 12, color: C.textSub }}>Latest: <StatusBadge s={last.STATUS} /> {last.NOTE || ''}</div>}
        </Panel>
      )}
    </div>
  )
}
