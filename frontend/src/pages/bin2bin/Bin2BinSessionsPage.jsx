import { useCallback, useEffect, useState } from 'react'
import { useNavigate, useSearchParams } from 'react-router-dom'
import { ClipboardCheck, Boxes, PackageX, Store, Layers, ListOrdered, ScrollText, Settings2, Download, Trash2, Search, HelpCircle,
  ArrowRight, ShieldCheck } from 'lucide-react'
import toast from 'react-hot-toast'
import { bin2binAPI, saveBlob } from '@/services/api'
import useAuthStore from '@/store/authStore'
import { C } from '@/theme/colors'
import { Panel, Banner, Kpi, Btn, Chip, DataTable, Checks, Modal, Sub, n, when, errText, ExportPage } from '@/components/sz1/Sz1Ui'
import { BbaHeader, StatusBadge, RULE_WORDS, STRATEGY_WORDS, LEVEL_WORDS, REASON_WORDS, fmtPct, inputStyle } from '@/components/bin2bin/BbaUi'

// BIN2BIN ALC — 3 · Sessions & Review. Every run: what it was given, the
// balance checks, the bins sent (and their article rows), the bins left and
// why, stores, categories, passes, the eligibility log; CSV exports; delete.
// Spec: docs/BIN2BIN_ALC_BLUEPRINT.md §7–§8, §15.5.

const TABS = [
  { key: 'aligned', label: 'Aligned bins', icon: Boxes }, { key: 'unaligned', label: 'Unaligned bins', icon: PackageX },
  { key: 'stores', label: 'Stores', icon: Store }, { key: 'categories', label: 'Categories', icon: Layers },
  { key: 'passes', label: 'By pass', icon: ListOrdered }, { key: 'log', label: 'Eligibility log', icon: ScrollText },
  { key: 'settings', label: 'Settings used', icon: Settings2 },
]

export default function Bin2BinSessionsPage() {
  return <ExportPage id="PAGE_BBA_SESSIONS"><Bin2BinSessionsPageBody /></ExportPage>
}

function Bin2BinSessionsPageBody() {
  const nav = useNavigate()
  const can = useAuthStore(s => s.can)
  const mayExport = can('PAGE_BBA_SESSIONS', 'EXPORT')
  const mayDelete = can('PAGE_BBA_SESSIONS', 'DELETE')
  const [sp, setSp] = useSearchParams()
  const [list, setList] = useState([])
  const [s, setS] = useState(null)
  const [tab, setTab] = useState('aligned')
  const [why, setWhy] = useState(null)
  const [del, setDel] = useState(false)
  const id = +sp.get('id') || list[0]?.SESSION_ID

  const loadList = useCallback(async () => {
    try { const { data: r } = await bin2binAPI.sessions(100); setList(r.data || []) } catch (e) { toast.error(errText(e, 'Sessions failed')) }
  }, [])
  useEffect(() => { loadList() }, [loadList])
  useEffect(() => {
    if (!id) { setS(null); return }
    bin2binAPI.session(id).then(({ data: r }) => setS(r.data)).catch(e => toast.error(errText(e, 'Session failed')))
  }, [id])

  const exportCsv = async what => {
    try { const res = await bin2binAPI.exportSession(id, what); saveBlob(res, `BIN2BIN_session${id}_${what}.csv`) }
    catch (e) { toast.error(errText(e, 'Export failed')) }
  }
  const openWhy = async bin => {
    try { const { data: r } = await bin2binAPI.why(id, bin); setWhy(r.data) } catch (e) { toast.error(errText(e, 'Why failed')) }
  }
  const doDelete = async () => {
    try { await bin2binAPI.deleteSession(id); toast.success(`Session ${id} deleted`); setDel(false); setSp({}); loadList() }
    catch (e) { toast.error(errText(e, 'Delete failed')) }
  }

  const st = s?.SETTINGS || {}
  const head = s?.SUMMARY_HEAD || {}
  const stored = s && !s.IS_DRY_RUN && ['PARKED', 'STOPPED', 'APPROVED'].includes(s.STATUS)
  const reasons = head.by_reason || {}

  return (
    <div className="space-y-3" style={{ paddingBottom: 12 }}>
      <BbaHeader scoped current="sessions" title="3 · Sessions & Review" onRefresh={() => { loadList(); if (id) bin2binAPI.session(id).then(({ data: r }) => setS(r.data)) }}
        subtitle="Every run is kept as a session with the pack and settings it used. Review what moved and what stayed, then export."
        tabs={s ? TABS.map(t => ({ ...t, badge: t.key === 'unaligned' && s.BINS_TOTAL != null ? { text: n(s.BINS_TOTAL - (s.BINS_ALIGNED || 0)), tone: 'amber' } : undefined })) : []}
        tab={tab} onTab={setTab}
        extra={<select style={{ ...inputStyle, width: 'auto' }} value={id || ''} onChange={e => setSp({ id: e.target.value })}>
          {list.map(x => <option key={x.SESSION_ID} value={x.SESSION_ID}>#{x.SESSION_ID} · {when(x.CREATED_AT)} · {x.IS_DRY_RUN ? 'dry run' : x.STATUS}</option>)}
        </select>} />

      {!list.length && <Banner tone="blue" label="No sessions" text="Run an allocation to see it here." action={<Btn onClick={() => nav('/bin2bin/run')}>Run</Btn>} />}

      {s && (
        <>
          <Panel collapsible={false}>
            <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6, alignItems: 'center' }}>
              <StatusBadge s={s.STATUS} />{s.IS_DRY_RUN ? <Chip>dry run</Chip> : null}{s.IS_PARTIAL ? <Chip tone="amber">partial (stopped)</Chip> : null}
              <Chip tone="indigo">{STRATEGY_WORDS[st.STRATEGY]}</Chip><Chip tone="indigo">{LEVEL_WORDS[st.ALLOC_LEVEL]}</Chip>
              <Chip tone="indigo">{st.THRESHOLD_PATTERN === 'CASCADING' ? `cascading ${st.THRESHOLD_START} → ${st.THRESHOLD_MIN} step ${st.THRESHOLD_STEP}` : `fixed ${st.THRESHOLD_START}%`}</Chip>
              <Chip tone="indigo">{RULE_WORDS[s.WAREHOUSE_RULE]}</Chip>
              <Chip>pack #{s.PACK_ID}</Chip><Chip>{s.CREATED_BY} · {when(s.CREATED_AT)}</Chip>
              {s.NOTE && <Chip tone="blue">{s.NOTE}</Chip>}
              <span style={{ marginLeft: 'auto', display: 'flex', gap: 6 }}>
                {mayExport && <>
                  <Btn icon={Download} disabled={!stored} onClick={() => exportCsv('aligned')} tip={stored ? 'Every aligned bin × article row' : 'Only stored runs (not dry runs) have rows'}>Aligned CSV</Btn>
                  <Btn icon={Download} disabled={!stored} onClick={() => exportCsv('unaligned')}>Unaligned CSV</Btn>
                  <Btn icon={Download} onClick={() => exportCsv('stores')}>Stores CSV</Btn>
                </>}
                {mayDelete && <Btn icon={Trash2} disabled={s.STATUS === 'APPROVED'} onClick={() => setDel(true)} tip="Delete this session and its rows">Delete</Btn>}
                {['PARKED', 'APPROVED'].includes(s.STATUS) && !s.IS_DRY_RUN && (
                  <Btn kind="primary" icon={ShieldCheck} onClick={() => nav(`/bin2bin/approve${s.STATUS === 'PARKED' ? `?id=${id}` : ''}`)}
                    tip="Re-check against live stock, post to Pend ALC, lock the bins, transfer list">{s.STATUS === 'PARKED' ? 'Approve →' : 'Release →'}</Btn>
                )}
              </span>
            </div>
          </Panel>
          {s.ERROR && <Banner tone="red" label={s.STATUS} text={s.ERROR} />}

          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(160px, 1fr))', gap: 10 }}>
            <Kpi k="Bins aligned" tone="green" v={n(s.BINS_ALIGNED)} x={s.BINS_TOTAL ? `of ${n(s.BINS_TOTAL)} · ${fmtPct((s.BINS_ALIGNED / s.BINS_TOTAL) * 100)}` : ''} />
            <Kpi k="Units moved" v={n(s.QTY_ALIGNED)} x={s.QTY_TOTAL ? `of ${n(s.QTY_TOTAL)}` : ''} />
            <Kpi k="Excess" v={fmtPct(s.EXCESS_PCT)} x={`${n(s.QTY_EXCESS)} units the stores did not need`} tone={(+s.EXCESS_PCT || 0) > 15 ? 'amber' : 'slate'} />
            <Kpi k="Requirement filled" v={s.REQ_TOTAL ? fmtPct((s.REQ_CONSUMED / s.REQ_TOTAL) * 100) : '—'} x={`${n(s.REQ_CONSUMED)} of ${n(s.REQ_TOTAL)}`} />
            <Kpi k="Stores served" v={n(s.STORES_SERVED)} x={`of ${n(s.STORES_TOTAL)}${s.CROSS_RDC_BINS ? ` · ${n(s.CROSS_RDC_BINS)} bins cross RDC` : ''}`} />
          </div>

          <Panel title="Balance checks" icon={ClipboardCheck} collapseKey="bba-ses-checks"
            right={(head.rdc_pairs || []).map(p => <Chip key={p.PAIR} tone={p.PAIR.split(' → ')[0] === p.PAIR.split(' → ')[1] ? 'slate' : 'amber'}>{p.PAIR}: {n(p.BINS)} bins</Chip>)}>
            <Checks items={s.CHECKS || []} />
          </Panel>

          {tab === 'aligned' && <AlignedTab sid={id} stored={stored} onWhy={openWhy} />}
          {tab === 'unaligned' && <UnalignedTab sid={id} stored={stored} reasons={reasons} onWhy={openWhy} />}
          {tab === 'stores' && <SummaryTab sid={id} what="stores" />}
          {tab === 'categories' && <SummaryTab sid={id} what="categories" />}
          {tab === 'passes' && (
            <Panel title="What each pass added" icon={ListOrdered} collapseKey="bba-ses-passes"
              tip="Bins aligned at a higher threshold are locked; lower passes retry only what is left.">
              <DataTable rows={(head.passes || []).map(p => ({ PASS_NO: p.pass_no, PHASE: p.phase, THRESHOLD: p.threshold, BINS: p.bins, UNITS: p.qty,
                EXCESS: p.excess, EXCESS_PCT: p.qty ? fmtPct((p.excess / p.qty) * 100) : '—', CUM_BINS: p.cum_bins, SECONDS: p.seconds }))}
                maxHeight={300} exportName={`BIN2BIN_session${id}_passes.csv`} />
            </Panel>
          )}
          {tab === 'log' && <LogTab sid={id} stored={stored} capped={head.log_capped} />}
          {tab === 'settings' && (
            <Panel title="Settings used" icon={Settings2} collapseKey="bba-ses-settings">
              <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(min(360px, 100%), 1fr))', gap: 12 }}>
                <div><Sub>Run settings</Sub><DataTable rows={Object.entries(st).map(([k, v]) => ({ SETTING: k, VALUE: String(v) }))} maxHeight={420} toolbar={false} /></div>
                <div>
                  <Sub>Pack and timings</Sub>
                  <DataTable toolbar={false} rows={[
                    { WHAT: 'Pack', VALUE: `#${s.pack?.BUILD_ID} · store list #${s.pack?.SCOPE_ID} · inventory #${s.pack?.INV_ID} · requirement #${s.pack?.REQ_ID}` },
                    { WHAT: 'Warehouse rule', VALUE: RULE_WORDS[s.WAREHOUSE_RULE] },
                    { WHAT: 'Thresholds', VALUE: (head.thresholds || []).join(' → ') },
                    { WHAT: 'Phases', VALUE: (head.phases || []).join(' → ') },
                    ...Object.entries(s.TIMINGS || {}).map(([k, v]) => ({ WHAT: `seconds · ${k}`, VALUE: String(v) })),
                  ]} />
                </div>
              </div>
            </Panel>
          )}
        </>
      )}

      <WhyModal why={why} onClose={() => setWhy(null)} />
      <Modal open={del} onClose={() => setDel(false)} title={`Delete session ${id}?`} icon={Trash2} width={460}
        footer={<><Btn onClick={() => setDel(false)}>Keep it</Btn><Btn kind="primary" icon={Trash2} onClick={doDelete}>Delete</Btn></>}>
        <div style={{ fontSize: 13, lineHeight: 1.6 }}>Removes the session and all its aligned rows, unaligned bins and log rows in one transaction. The pack and inputs stay.</div>
      </Modal>
    </div>
  )
}

function AlignedTab({ sid, stored, onWhy }) {
  const [q, setQ] = useState('')
  const [data, setData] = useState(null)
  const [rows, setRows] = useState(null)
  const load = useCallback(async () => {
    if (!stored) return
    try { const { data: r } = await bin2binAPI.aligned(sid, { search: q || undefined, top: 3000 }); setData(r.data) } catch (e) { toast.error(errText(e, 'Aligned bins failed')) }
  }, [sid, q, stored])
  useEffect(() => { load() }, [load])
  const open = async bin => {
    try { const { data: r } = await bin2binAPI.binRows(sid, bin); setRows({ bin, rows: r.data }) } catch (e) { toast.error(errText(e, 'Rows failed')) }
  }
  if (!stored) return <Banner tone="blue" label="Dry run" text="A dry run keeps its totals, stores, categories and passes, but no bin rows. Run it for real to see them." />
  return (
    <Panel title="Bins sent — each one whole, to one store" icon={Boxes} collapseKey="bba-ses-aligned"
      right={<SearchBox value={q} onChange={setQ} placeholder="bin, store, category" />}>
      <DataTable rows={(data?.rows || []).map(r => ({ ...r, CROSS_RDC: !!r.CROSS_RDC }))} maxHeight={520}
        exportName={`BIN2BIN_session${sid}_aligned_bins.csv`} onRow={r => open(r.BIN)} empty="No bin was aligned." />
      {data && <div style={{ fontSize: 11.5, color: C.textMuted, marginTop: 6 }}>{n(data.total)} bins{data.total > (data.rows || []).length ? ` · first ${n(data.rows.length)} shown` : ''} · click a bin for its articles</div>}
      <Modal open={!!rows} onClose={() => setRows(null)} title={rows ? `Bin ${rows.bin}` : ''} icon={Boxes} width={1000}
        footer={rows && <Btn icon={HelpCircle} onClick={() => { const b = rows.bin; setRows(null); onWhy(b) }}>Why this store?</Btn>}>
        {rows && <DataTable rows={rows.rows} maxHeight={460} exportName={`BIN2BIN_session${sid}_${rows.bin}.csv`} />}
      </Modal>
    </Panel>
  )
}

function UnalignedTab({ sid, stored, reasons, onWhy }) {
  const [reason, setReason] = useState(null)
  const [q, setQ] = useState('')
  const [data, setData] = useState(null)
  useEffect(() => {
    if (!stored) return
    bin2binAPI.unaligned(sid, { reason: reason || undefined, search: q || undefined, top: 3000 }).then(({ data: r }) => setData(r.data))
      .catch(e => toast.error(errText(e, 'Unaligned bins failed')))
  }, [sid, reason, q, stored])
  return (
    <>
      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(180px, 1fr))', gap: 8 }}>
        {Object.entries(reasons).sort((a, b) => b[1] - a[1]).map(([k, v]) => (
          <button key={k} type="button" onClick={() => setReason(reason === k ? null : k)} style={{ textAlign: 'left', cursor: 'pointer', borderRadius: 12,
            border: `1.5px solid ${reason === k ? C.primary : C.cardBorder}`, background: reason === k ? C.primaryLt : '#fff', padding: '10px 12px' }}>
            <div style={{ fontSize: 11.5, color: C.textSub, fontWeight: 700 }}>{REASON_WORDS[k]?.name || k}</div>
            <div style={{ fontSize: 20, fontWeight: 800 }}>{n(v)}</div>
            <div style={{ fontSize: 11, color: C.textMuted, lineHeight: 1.4 }}>{REASON_WORDS[k]?.help}</div>
          </button>
        ))}
      </div>
      {!stored ? <Banner tone="blue" label="Dry run" text="The counts by reason are above; the bin list is kept for stored runs only." /> : (
        <Panel title={reason ? `Bins left — ${REASON_WORDS[reason]?.name || reason}` : 'Bins left in the warehouse'} icon={PackageX} collapseKey="bba-ses-unaligned"
          right={<SearchBox value={q} onChange={setQ} placeholder="bin or store" />}>
          <DataTable rows={data?.rows || []} maxHeight={520} exportName={`BIN2BIN_session${sid}_unaligned.csv`} onRow={r => onWhy(r.BIN)}
            empty="Every bin was aligned." />
          {data && <div style={{ fontSize: 11.5, color: C.textMuted, marginTop: 6 }}>{n(data.total)} bins · click a bin to see why it stayed</div>}
        </Panel>
      )}
    </>
  )
}

function SummaryTab({ sid, what }) {
  const [rows, setRows] = useState(null)
  useEffect(() => {
    (what === 'stores' ? bin2binAPI.stores(sid) : bin2binAPI.categories(sid)).then(({ data: r }) => setRows(r.data)).catch(() => setRows([]))
  }, [sid, what])
  return (
    <Panel title={what === 'stores' ? 'Per store — what it received against its requirement' : 'Per category — bin units, what moved, excess'}
      icon={what === 'stores' ? Store : Layers} collapseKey={`bba-ses-${what}`}>
      <DataTable rows={rows || []} maxHeight={560} exportName={`BIN2BIN_session${sid}_${what}.csv`} />
    </Panel>
  )
}

function LogTab({ sid, stored, capped }) {
  const [bin, setBin] = useState('')
  const [store, setStore] = useState('')
  const [data, setData] = useState(null)
  useEffect(() => {
    if (!stored) return
    bin2binAPI.log(sid, { bin: bin || undefined, store: store || undefined, top: 3000 }).then(({ data: r }) => setData(r.data))
      .catch(e => toast.error(errText(e, 'Log failed')))
  }, [sid, bin, store, stored])
  if (!stored) return <Banner tone="blue" label="Dry run" text="The eligibility log is kept for stored runs only." />
  return (
    <Panel title="Eligibility log — every candidate the run scored" icon={ScrollText} collapseKey="bba-ses-log"
      right={<><SearchBox value={bin} onChange={setBin} placeholder="bin" /><SearchBox value={store} onChange={setStore} placeholder="store" /></>}>
      {capped && <div style={{ marginBottom: 8 }}><Banner tone="amber" label="Capped" text="The log reached its row cap during the run — later candidates were not written." /></div>}
      <DataTable rows={(data?.rows || []).map(r => ({ ...r, IS_ELIGIBLE: !!r.IS_ELIGIBLE, IS_CHOSEN: !!r.IS_CHOSEN }))} maxHeight={520}
        exportName={`BIN2BIN_session${sid}_log.csv`} />
      {data && <div style={{ fontSize: 11.5, color: C.textMuted, marginTop: 6 }}>{n(data.total)} rows match</div>}
    </Panel>
  )
}

function SearchBox({ value, onChange, placeholder }) {
  const [v, setV] = useState(value)
  useEffect(() => { const t = setTimeout(() => onChange(v), 400); return () => clearTimeout(t) }, [v])   // eslint-disable-line react-hooks/exhaustive-deps
  return (
    <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6, border: `1px solid ${C.inputBd}`, borderRadius: 8, padding: '3px 8px', background: '#fff' }}>
      <Search size={13} color={C.textMuted} />
      <input value={v} onChange={e => setV(e.target.value)} placeholder={placeholder}
        style={{ border: 'none', outline: 'none', fontSize: 12, width: 140, background: 'transparent', color: C.text }} />
    </span>
  )
}

/** One bin’s story: what it holds, where it went or why it stayed, the candidates at each pass. */
function WhyModal({ why, onClose }) {
  return (
    <Modal open={!!why} onClose={onClose} title={why ? `Why? · ${why.bin}` : ''} icon={HelpCircle} width={980}>
      {why && (
        <div style={{ display: 'grid', gap: 12 }}>
          {why.sent && <Banner tone="green" label="Sent" text={`Whole bin (${n(why.total)} units) → ${why.sent.ST_CD} ${why.sent.ST_NM || ''} at ${fmtPct(why.sent.CONT_PERCENT)} `
            + `(threshold ${why.sent.THRESHOLD_USED}%, ${why.sent.PHASE} phase, pass ${why.sent.PASS_NO}). The store needed ${n(why.sent.TOTAL_MIN_BIN_REV_QTY_BIN_WISE)} of its ${n(why.sent.TOTAL_QTY_BIN_WISE)} units.`} />}
          {why.stayed && <Banner tone="amber" label={REASON_WORDS[why.stayed.REASON]?.name || why.stayed.REASON}
            text={`${REASON_WORDS[why.stayed.REASON]?.help || ''} Best store at the end: ${why.stayed.BEST_ST_CD || '—'} (${fmtPct(why.stayed.BEST_CONT_PCT)}). `
              + `Best before any competition: ${why.stayed.CEILING_ST_CD || '—'} (${fmtPct(why.stayed.CEILING_CONT_PCT)}).`} />}
          <div><Sub>What the bin holds</Sub><DataTable rows={why.contents} maxHeight={200} exportName={`BIN2BIN_${why.bin}_contents.csv`} /></div>
          {why.passes.map(p => (
            <div key={p.PASS_NO}>
              <Sub>Pass {p.PASS_NO} · {p.PHASE} · threshold {p.THRESHOLD}%</Sub>
              <div style={{ display: 'grid', gap: 4 }}>
                {p.candidates.map(c => (
                  <div key={`${p.PASS_NO}-${c.ST_CD}`} style={{ display: 'grid', gridTemplateColumns: '90px 1fr 70px 110px', gap: 8, alignItems: 'center', fontSize: 12 }}>
                    <span style={{ fontWeight: c.IS_CHOSEN ? 800 : 600 }}>{c.ST_CD}</span>
                    <span style={{ position: 'relative', height: 12, background: '#f1f5f9', borderRadius: 4 }}>
                      <span style={{ position: 'absolute', left: 0, top: 0, bottom: 0, width: `${Math.min(100, c.CONT_PCT)}%`, borderRadius: 4,
                                     background: c.IS_CHOSEN ? C.green : c.IS_ELIGIBLE ? '#86efac' : '#a5b4fc' }} />
                      <span style={{ position: 'absolute', top: -3, bottom: -3, width: 2, left: `${p.THRESHOLD}%`, background: C.red }} />
                    </span>
                    <span style={{ textAlign: 'right', fontVariantNumeric: 'tabular-nums' }}>{fmtPct(c.CONT_PCT)}</span>
                    <span style={{ color: c.IS_CHOSEN ? C.green : C.textMuted }}>{c.IS_CHOSEN ? 'chosen' : `${n(c.POTENTIAL_QTY)} of ${n(c.TOTAL_BIN_QTY)}`}</span>
                  </div>
                ))}
              </div>
            </div>
          ))}
          {!why.passes.length && <div style={{ fontSize: 12, color: C.textMuted }}>No candidate was logged for this bin (log off, or no store wanted any of it).</div>}
          {why.takers?.length > 0 && (
            <div>
              <Sub>Who used {why.stayed?.CEILING_ST_CD}’s requirement first</Sub>
              <DataTable rows={why.takers} maxHeight={200} toolbar={false} />
              <div style={{ fontSize: 11.5, color: C.textSub, marginTop: 4, display: 'flex', alignItems: 'center', gap: 4 }}>
                <ArrowRight size={12} /> Try “Biggest bins first” or the other strategy to change who is served first.</div>
            </div>
          )}
        </div>
      )}
    </Modal>
  )
}
