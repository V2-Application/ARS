/**
 * Reports › CONT% Plan — change the CONT% plans (Master_CONT_<grid>) through requests:
 * a maker edits plans (each one adds up to 100%), parks them, the approvers Settings ›
 * Approvals names clear them, and the last approval writes the plan table (backend
 * services/cont_plan.py on the approval engine, services/approvals).
 *
 *   Plans       a tab per grid, one MAJ_CAT: CO + every store's plan, total, open requests;
 *               edit one plan or the same plan for several selected stores
 *   Requests    the maker's own requests (draft → submit for good or for a period,
 *               returned → update, withdraw)
 *   Approvals   requests waiting for this user's approval
 *   Dated       every dated change (a plan for a period): not started / running / ended;
 *               cancel one not started (maker or approver), end a running one (approver)
 *   History     every value an approved request wrote (and dated changes starting /
 *               ending): from → to, maker, approvers
 *   Levels      who approves (read-only): the CONT% Plan rows of Settings › Approvals
 *   Monthly plans  the monthly plans in Snowflake, loaded by one Get Data job per grid (2026-12-07):
 *               grid → job links, Auto (off / submit for approval / apply), Set up / Load now / Run now
 *               (admins), every run (ContPlanSnowflake.jsx, 2026-12-04)
 *   Upload      a window: template → filled file checked → a draft request (Upload plans)
 * Every transaction e-mails the people concerned; the request window shows the e-mails.
 * Access: View; Make changes (EDIT); Upload plans (UPLOAD); Approve; Export (CSV).
 * Who approves is edited in Settings › Approvals (Manage approvals). URL: ?tab=&grid=&mc=&req= (req = an open request window).
 */
import { useCallback, useEffect, useMemo, useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import { Percent, Loader2, Pencil, Inbox, History, Layers, ListChecks, RefreshCw, CalendarClock, Upload, Ban, StopCircle, Snowflake } from 'lucide-react'
import toast from 'react-hot-toast'
import { contPlanAPI } from '../services/api'
import useAuthStore from '@/store/authStore'
import SearchableSelect from '@/components/ui/SearchableSelect'
import ScopeNote from '@/components/rls/ScopeNote'
import { GhTable, Kpi, fmt, Fig } from '@/components/reports/GhTable'
import { PlanEditor, RequestModal, StatusChip, PeriodChip, PERIOD_TEXT, Levels, SET_LABEL, pctx, kindText } from './ContPlanEditor'
import UploadModal from './ContPlanUpload'
import SnowflakeTab from './ContPlanSnowflake'
import WhoApproves from '@/components/approvals/WhoApproves'

const PAGE = 'PAGE_CONT_PLAN'
const PREFS = 'contPlan.table.'
// access: export-open — the page's GhTables show CSV only on can(PAGE, 'EXPORT') (exportPage)
const TABS = [
  { k: 'plans', label: 'Plans', icon: Percent },
  { k: 'mine', label: 'My requests', icon: ListChecks },
  { k: 'approve', label: 'Approvals', icon: Inbox },
  { k: 'dated', label: 'Dated changes', icon: CalendarClock },
  { k: 'history', label: 'History', icon: History },
  { k: 'levels', label: 'Who approves', icon: Layers },
  { k: 'snowflake', label: 'Monthly plans', icon: Snowflake },
]
const KIND = { CO: 'National (CO)', OWN: 'Own plan', USES_CO: 'Uses CO' }

export default function ContPlanPage() {
  const [params, setParams] = useSearchParams()
  const tab = TABS.some(t => t.k === params.get('tab')) ? params.get('tab') : 'plans'
  const gridQ = params.get('grid') || ''
  const mc = (params.get('mc') || '').toUpperCase()
  const reqQ = Number(params.get('req')) || null
  const storeCan = useAuthStore(s => s.can)
  const isAdmin = useAuthStore(s => s.roles.includes('ADMIN'))
  const can = (page, action) => isAdmin || storeCan(page, action)      // ADMIN: every action here (like SUPER_ADMIN)
  const canEdit = can(PAGE, 'EDIT'), canApprove = can(PAGE, 'APPROVE'), canUpload = can(PAGE, 'UPLOAD')
  const canSettings = can('APPROVALS', 'VIEW')
  const [uploading, setUploading] = useState(false)
  const setQ = useCallback((patch) => setParams(p => {
    const n = new URLSearchParams(p)
    Object.entries(patch).forEach(([k, v]) => (v ? n.set(k, v) : n.delete(k)))
    return n
  }, { replace: true }), [setParams])

  const [grids, setGrids] = useState([])
  const [counts, setCounts] = useState({ mine: 0, approve: 0 })
  const refreshCounts = useCallback(() => {
    window.dispatchEvent(new Event('ars:bell'))         // the header bell reads its items again
    Promise.all([contPlanAPI.requests('mine'), contPlanAPI.requests('approve')])
      .then(([a, b]) => setCounts({ mine: a.data.data.filter(r => ['DRAFT', 'RETURNED'].includes(r.STATUS)).length, approve: b.data.data.length }))
      .catch(() => {})
  }, [])
  useEffect(() => {
    contPlanAPI.grids().then(r => setGrids(r.data.data)).catch(e => toast.error(e?.response?.data?.detail || 'Could not read the plan tables'))
    refreshCounts()
  }, [refreshCounts])
  const grid = gridQ || grids[0]?.GRID || ''

  return (
    <div className="p-4 space-y-3">
      <div className="flex flex-wrap items-start gap-3">
        <div className="flex items-center gap-2">
          <Percent size={22} className="text-indigo-600" />
          <div>
            <h1 className="text-lg font-bold text-gray-900">CONT% Plan <ScopeNote className="ml-1 align-middle" /></h1>
            <p className="text-xs text-gray-500">Change the CONT% plans per grid, for good or for a period: every plan adds up to 100%, changes stay parked until approved (Settings › Approvals says who), and only the last approval writes Master_CONT_&lt;grid&gt;.</p>
          </div>
        </div>
        <div className="flex-1" />
        {canUpload && grids.length > 0 && (
          <button onClick={() => setUploading(true)} className="flex items-center gap-1 px-3 py-1.5 rounded border border-indigo-300 text-indigo-700 text-xs font-semibold hover:bg-indigo-50">
            <Upload size={13} /> Upload plans
          </button>
        )}
      </div>
      <div className="flex flex-wrap gap-1 border-b-2 border-gray-200">
        {TABS.map(t => {
          const on = t.k === tab
          const n = t.k === 'mine' ? counts.mine : t.k === 'approve' ? counts.approve : 0
          return (
            <button key={t.k} onClick={() => setQ({ tab: t.k === 'plans' ? '' : t.k })}
              className={`flex items-center gap-1.5 px-3.5 py-1.5 text-xs font-semibold rounded-t border border-b-0 -mb-0.5 ${on ? 'bg-white border-gray-200 border-t-2 border-t-indigo-600 text-indigo-700' : 'bg-gray-50 border-transparent text-gray-500 hover:text-gray-800 hover:bg-gray-100'}`}>
              <t.icon size={13} /> {t.label}{n ? <span className="ml-0.5 px-1.5 rounded-full bg-violet-100 text-violet-800 text-[10.5px]">{n}</span> : ''}
            </button>
          )
        })}
      </div>
      {tab === 'plans' && <PlansTab grids={grids} grid={grid} mc={mc} setQ={setQ} canEdit={canEdit} onChanged={refreshCounts} />}
      {(tab === 'mine' || tab === 'approve') && <RequestsTab box={tab} setQ={setQ} counts={refreshCounts} />}
      {tab === 'dated' && <DatedTab grids={grids} grid={gridQ} mc={mc} setQ={setQ} canEdit={canEdit} canApprove={canApprove} />}
      {tab === 'history' && <HistoryTab grids={grids} grid={gridQ} mc={mc} setQ={setQ} />}
      {tab === 'levels' && <LevelsTab canSettings={canSettings} />}
      {tab === 'snowflake' && <SnowflakeTab setQ={setQ} canUpload={canUpload} />}
      {reqQ && (
        <RequestModal id={reqQ} canEdit={canEdit} canApprove={canApprove} onClose={() => setQ({ req: '' })}
          onChanged={refreshCounts}
          onEditPlan={(d, p) => setQ({ req: '', tab: '', grid: d.GRID, mc: p.MAJ_CAT, edit: `${p.ST_CD}`, into: String(d.REQ_ID) })} />
      )}
      {uploading && (
        <UploadModal grids={grids} grid={grid} mc={mc} onClose={() => setUploading(false)}
          onDone={(req) => { setUploading(false); refreshCounts(); setQ({ req: String(req.REQ_ID) }) }} />
      )}
    </div>
  )
}

// ── Plans ────────────────────────────────────────────────────────────────────
function PlansTab({ grids, grid, mc, setQ, canEdit, onChanged }) {
  const [params] = useSearchParams()
  const [mcs, setMcs] = useState(null)
  const [onlyBadMc, setOnlyBadMc] = useState(false)
  const [data, setData] = useState(null)
  const [loading, setLoading] = useState(false)
  const [onlyBad, setOnlyBad] = useState(false)
  const [sel, setSel] = useState([])
  const [editing, setEditing] = useState(null)       // {stores, start?, reqId?}
  const g = grids.find(x => x.GRID === grid)

  useEffect(() => {
    if (!grid) return
    setMcs(null)
    contPlanAPI.majcats(grid).then(r => setMcs(r.data.data)).catch(e => { toast.error(e?.response?.data?.detail || 'Could not read the MAJ_CATs'); setMcs([]) })
  }, [grid])
  const load = useCallback(() => {
    if (!grid || !mc) { setData(null); return }
    setLoading(true)
    contPlanAPI.plans(grid, mc).then(r => setData(r.data.data))
      .catch(e => { toast.error(e?.response?.data?.detail || 'Could not read the plans'); setData(null) })
      .finally(() => setLoading(false))
  }, [grid, mc])
  useEffect(() => { load(); setSel([]) }, [load])

  // opened from a returned request's "Edit": ?edit=ST_CD&into=REQ_ID — start from the request's new values
  const editQ = params.get('edit'), intoQ = Number(params.get('into')) || null
  useEffect(() => {
    if (!data || !editQ) return
    const go = async () => {
      let start = null
      if (intoQ) {
        try {
          const r = await contPlanAPI.requestPlans(intoQ, data.maj_cat)       // that MAJ_CAT's plans (a big request too)
          const p = r.data.data.plans.find(x => x.ST_CD === editQ && x.MAJ_CAT === data.maj_cat)
          if (p) start = Object.fromEntries(p.VALUES.map(x => [x.VALUE, x.NEW]))
        } catch { /* start from the live plan */ }
      }
      setEditing({ stores: [editQ], start, reqId: intoQ })
      setQ({ edit: '', into: '' })
    }
    go()
  }, [data, editQ, intoQ, setQ])

  const rows = useMemo(() => (data?.rows || []).filter(r => !onlyBad || !r.OK), [data, onlyBad])
  const mcList = useMemo(() => (mcs || []).filter(m => !onlyBadMc || m.NOT_100 > 0), [mcs, onlyBadMc])
  const dp = data?.size ? 1 : 0
  const toggle = (st) => setSel(s => (s.includes(st) ? s.filter(x => x !== st) : [...s, st]))

  const cols = data ? [
    ...(canEdit ? [{ key: 'SEL', label: '', w: 34, value: r => (sel.includes(r.ST_CD) ? 1 : 0),
      render: r => (r.ST_CD === 'CO' && !data.can_edit_co ? null
        : <input type="checkbox" checked={sel.includes(r.ST_CD)} onChange={() => toggle(r.ST_CD)} onClick={e => e.stopPropagation()} aria-label={`Select ${r.ST_CD}`} />) }] : []),
    { key: 'ST_CD', label: 'ST_CD', render: r => <span className="font-semibold text-gray-800">{r.ST_CD}</span> },
    { key: 'ST_NM', label: 'STORE' },
    { key: 'RDC', label: 'RDC' },
    { key: 'KIND', label: 'PLAN', value: r => KIND[r.KIND], render: r => <span className={r.KIND === 'USES_CO' ? 'text-gray-400 italic' : r.KIND === 'CO' ? 'font-semibold text-indigo-700' : ''}>{KIND[r.KIND]}</span> },
    ...data.values.map(v => ({
      key: `V:${v}`, label: v, align: 'right', tip: data.size ? `${SET_LABEL[sizeSetOf(v)]}` : undefined,
      value: r => r.VALUES[v] ?? null,
      render: r => (r.VALUES[v] == null ? <span className="text-gray-300">—</span>
        : <span className={r.KIND === 'USES_CO' ? 'text-gray-400 italic' : ''}>{pctx(r.VALUES[v], dp)}</span>),
    })),
    { key: 'TOTAL', label: data.size ? 'SETS' : 'TOTAL', align: 'right',
      value: r => r.TOTAL,
      render: r => (data.size
        ? <span className={r.OK ? 'text-emerald-700' : 'font-semibold text-rose-700'} title={Object.entries(r.SETS).map(([k, s]) => `${SET_LABEL[k]} ${pctx(s, 0)}`).join('\n')}>
            {Object.entries(r.SETS).filter(([, s]) => Math.abs(s) > 1e-9).map(([k, s]) => `${k[0]} ${pctx(s, 0)}`).join(' · ') || '—'}
          </span>
        : <span className={r.OK ? 'text-emerald-700' : 'font-semibold text-rose-700'}>{pctx(r.TOTAL, dp)}</span>) },
    { key: 'STATUS', label: 'STATUS', w: 260,
      value: r => `${r.OK ? 'OK' : 'NOT 100'} ${r.REQUESTS.map(q => q.REQ_ID).join(' ')} ${(r.PERIODS || []).map(p => `${p.STATUS} ${p.REQ_ID}`).join(' ')}`,
      render: r => (
        <span className="flex flex-wrap gap-1">
          {!r.OK && <span className="px-1.5 rounded bg-rose-50 text-rose-700 font-semibold" title={r.ISSUES.join('\n')}>Not 100%</span>}
          {(r.PERIODS || []).map(p => (
            <button key={p.ID} onClick={e => { e.stopPropagation(); setQ({ req: String(p.REQ_ID) }) }}
              className={`flex items-center gap-0.5 px-1.5 rounded hover:underline ${p.STATUS === 'ACTIVE' ? 'bg-indigo-100 text-indigo-800' : 'bg-sky-50 text-sky-800'}`}
              title={`Dated change REQ-${p.REQ_ID}: ${p.VALID_FROM} → ${p.VALID_TO || 'no end'} (${PERIOD_TEXT[p.STATUS]})`}>
              <CalendarClock size={10} /> {p.STATUS === 'ACTIVE' ? `Dated until ${p.VALID_TO}` : `Dated from ${p.VALID_FROM}`}
            </button>
          ))}
          {r.REQUESTS.map(q => (
            <button key={q.REQ_ID} onClick={e => { e.stopPropagation(); setQ({ req: String(q.REQ_ID) }) }}
              className={`px-1.5 rounded ${q.STATUS === 'PARKED' ? 'bg-violet-50 text-violet-800' : 'bg-amber-50 text-amber-800'} hover:underline`}
              title={`${q.STATUS} · ${q.CREATED_BY}`}>
              {q.STATUS === 'PARKED' ? 'Parked' : q.STATUS === 'DRAFT' ? 'My draft' : 'Returned'} · REQ-{q.REQ_ID}
            </button>
          ))}
        </span>) },
    ...(canEdit ? [{ key: 'EDIT', label: '', w: 70, value: () => '',
      render: r => (r.ST_CD === 'CO' && !data.can_edit_co ? null
        : <button onClick={e => { e.stopPropagation(); setEditing({ stores: [r.ST_CD] }) }} className="flex items-center gap-1 text-indigo-700 hover:underline"><Pencil size={11} /> {r.KIND === 'USES_CO' ? 'Make own' : 'Edit'}</button>) }] : []),
  ] : []

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap gap-1">
        {grids.map(x => (
          <button key={x.GRID} onClick={() => setQ({ grid: x.GRID, mc: '' })}
            className={`px-3 py-1 text-xs font-semibold rounded-full border ${x.GRID === grid ? 'bg-indigo-600 text-white border-indigo-600' : 'bg-white text-gray-600 border-gray-300 hover:border-indigo-300'}`}
            title={x.TABLE}>{x.GRID}</button>
        ))}
      </div>
      <div className="flex flex-wrap items-center gap-3 text-xs">
        <label className="flex items-center gap-1 text-gray-600">MAJ_CAT
          {/* type any part of the name: "jeans" finds M_JEANS and L_JEANS */}
          <SearchableSelect value={mc} onChange={v => setQ({ mc: v })} className="min-w-[260px]"
            placeholder={mcs ? 'Pick a MAJ_CAT…' : 'Reading…'} searchPlaceholder="Type part of a MAJ_CAT, e.g. jeans"
            options={mcList.map(m => ({ value: m.MAJ_CAT, label: `${m.MAJ_CAT} — ${fmt(m.PLANS)} plans${m.NOT_100 ? `, ${fmt(m.NOT_100)} not 100%` : ''}` }))} />
        </label>
        <label className="flex items-center gap-1 text-gray-600"><input type="checkbox" checked={onlyBadMc} onChange={e => setOnlyBadMc(e.target.checked)} /> Only MAJ_CATs with plans not 100%</label>
        {mcs && <span className="text-gray-400">{fmt(mcs.length)} MAJ_CAT · {fmt(mcs.reduce((a, m) => a + m.NOT_100, 0))} plans not 100% in {grid}</span>}
        <div className="flex-1" />
        {data && <label className="flex items-center gap-1 text-gray-600"><input type="checkbox" checked={onlyBad} onChange={e => setOnlyBad(e.target.checked)} /> Only plans not 100%</label>}
        {canEdit && sel.length > 0 && (
          <button onClick={() => setEditing({ stores: sel })} className="flex items-center gap-1 px-3 py-1.5 rounded bg-indigo-600 text-white font-semibold hover:bg-indigo-700">
            <Pencil size={12} /> Edit {sel.length} selected as one plan
          </button>
        )}
        <button onClick={load} disabled={loading || !mc} className="flex items-center gap-1 px-3 py-1.5 border border-gray-300 rounded hover:bg-gray-50 disabled:opacity-50">
          {loading ? <Loader2 size={13} className="animate-spin" /> : <RefreshCw size={13} />} Re-read
        </button>
      </div>
      {!mc && <div className="text-sm text-gray-500 py-6 text-center">Pick a MAJ_CAT to see its {grid} plans.</div>}
      {mc && loading && !data && <div className="flex items-center justify-center gap-2 text-sm text-gray-500 py-8"><Loader2 size={16} className="animate-spin" /> Reading the plans…</div>}
      {data && (
        <>
          <div className="flex flex-wrap gap-2">
            <Kpi label="Plans" value={fmt(data.summary.PLANS)} sub={`own plans + CO in ${data.table}`} />
            <Kpi label="Not 100%" value={fmt(data.summary.NOT_100)} tone={data.summary.NOT_100 ? 'text-rose-700' : 'text-emerald-700'}
              sub={data.size ? 'a size set in use not 100%' : 'total not 100%'} active={onlyBad} onClick={() => setOnlyBad(b => !b)} />
            <Kpi label="Uses CO" value={fmt(data.summary.USES_CO)} sub="stores with no plan of their own" />
            <Kpi label="Parked" value={fmt(data.summary.PARKED)} tone="text-violet-700" sub="requests waiting for approval" />
          </div>
          {data.size && <div className="text-[11px] text-gray-500">Size curve: each size set adds up to 100% on its own — free size (A / NA), letter (XS…6XL), numeric (28…44), age (6-9M, 8-9Y). A set not in use stays at 0%.</div>}
          <GhTable id={`plans.${grid}`} prefsPrefix={PREFS} exportPage={PAGE} wrapHeader compact rows={rows} columns={cols}
            rowKey={r => r.ST_CD} stickyFirst maxHeight="60vh" csvName={`cont_plan_${grid}_${mc}`}
            rowClass={r => (r.KIND === 'CO' ? 'bg-indigo-50/40' : '')}
            emptyText={onlyBad ? 'Every plan adds up to 100%.' : 'No plans.'} />
        </>
      )}
      {editing && data && (
        <PlanEditor grid={grid} data={data} stores={editing.stores} start={editing.start} reqId={editing.reqId}
          onClose={() => setEditing(null)}
          onSaved={(req) => { setEditing(null); setSel([]); load(); onChanged(); setQ({ req: String(req.REQ_ID) }) }} />
      )}
      {g && <div className="text-[11px] text-gray-400">Plan table {g.TABLE} · value column {g.VALUE_COL}. Grid Builder reads it at the next build of the {grid} grid{g.SIZE ? '; allocation reads the size curve live in every run' : ''}.</div>}
    </div>
  )
}
const sizeSetOf = (v) => {
  const s = String(v).trim().toUpperCase()
  if (['A', 'NA', 'FS', 'FREE', 'FREE SIZE'].includes(s)) return 'FREE'
  if (/^(\d*X*S|M|\d*X*L|XXS|XXL|XXXL)$/.test(s)) return 'LETTER'
  if (/^\d+(\.\d+)?$/.test(s)) return 'NUMERIC'
  if (/^\d+(\s*-\s*\d+)?\s*[YM]$/.test(s)) return 'AGE'
  return 'OTHER'
}

// ── Requests / Approvals ─────────────────────────────────────────────────────
function RequestsTab({ box, setQ, counts }) {
  const [rows, setRows] = useState(null)
  const [all, setAll] = useState(false)
  const load = useCallback(() => {
    setRows(null)
    contPlanAPI.requests(box === 'mine' && all ? 'all' : box).then(r => setRows(r.data.data))
      .catch(e => { toast.error(e?.response?.data?.detail || 'Could not read the requests'); setRows([]) })
  }, [box, all])
  useEffect(() => { load(); counts() }, [load, counts])
  const cols = [
    { key: 'REQ_ID', label: 'REQUEST', render: r => <span className="font-semibold text-indigo-700">REQ-{r.REQ_ID}</span> },
    { key: 'GRID', label: 'GRID' },
    { key: 'STATUS', label: 'STATUS', render: r => <StatusChip s={r.STATUS} /> },
    { key: 'KIND', label: 'WHEN', value: kindText, render: r => (r.KIND === 'DATED' ? <span className="text-sky-800">{kindText(r)}</span> : <span className="text-gray-500">For good</span>) },
    { key: 'SOURCE', label: 'FROM', value: r => (r.SOURCE === 'UPLOAD' ? `File ${r.FILE_NAME || ''}` : r.SOURCE === 'GET_DATA' ? (r.FILE_NAME || 'Get Data job')
      : r.SOURCE === 'SNOWFLAKE' ? (r.FILE_NAME || 'Monthly plan (Get Data)') : 'Screen') },
    { key: 'LEVELS', label: 'APPROVAL', w: 260, value: r => r.LEVEL_DONE, render: r => <Levels r={r} /> },
    { key: 'PLANS', label: 'PLANS', align: 'right' },
    { key: 'STORES', label: 'STORES', align: 'right', render: r => <span><Fig v={r.STORES} />{r.HAS_CO ? ' + CO' : ''}</span> },
    { key: 'MAJ_CATS', label: 'MAJ_CAT', align: 'right' },
    { key: 'MAX_MOVE', label: 'BIGGEST MOVE (PTS)', align: 'right' },
    { key: 'CREATED_BY', label: 'MAKER', value: r => r.CREATED_NAME || r.CREATED_BY },
    { key: 'SUBMITTED_AT', label: 'SUBMITTED' },
    { key: 'UPDATED_AT', label: 'UPDATED' },
    { key: 'REMARKS', label: 'REMARKS', w: 260 },
  ]
  return (
    <div className="space-y-2">
      <div className="flex flex-wrap items-center gap-3 text-xs text-gray-600">
        {box === 'mine'
          ? <>Your requests: a <b>draft</b> collects plans until you submit it; a <b>returned</b> one comes back with the approver's comment to change and submit again.
              <label className="flex items-center gap-1"><input type="checkbox" checked={all} onChange={e => setAll(e.target.checked)} /> Everyone's requests</label></>
          : <>Requests waiting for your approval (Settings › Approvals names the approvers). You never approve your own request.</>}
        <div className="flex-1" />
        <button onClick={load} className="flex items-center gap-1 px-3 py-1.5 border border-gray-300 rounded hover:bg-gray-50"><RefreshCw size={13} /> Re-read</button>
      </div>
      {!rows ? <div className="flex items-center justify-center gap-2 text-sm text-gray-500 py-8"><Loader2 size={16} className="animate-spin" /> Reading…</div> : (
        <GhTable id={`requests.${box}`} prefsPrefix={PREFS} exportPage={PAGE} wrapHeader compact rows={rows} columns={cols}
          rowKey={r => r.REQ_ID} onRowClick={r => setQ({ req: String(r.REQ_ID) })} maxHeight="65vh" csvName={`cont_plan_requests_${box}`}
          emptyText={box === 'mine' ? 'No requests yet — edit a plan on the Plans tab to start one.' : 'Nothing waiting for you.'} />
      )}
    </div>
  )
}

// ── Dated changes ────────────────────────────────────────────────────────────
const SHOW = { OPEN: 'Not started + running', ACTIVE: 'Running', PENDING: 'Not started', ENDED: 'Ended / cancelled', ALL: 'All' }

function DatedTab({ grids, grid, mc, setQ, canEdit, canApprove }) {
  const me = useAuthStore(s => s.user?.username)
  const [rows, setRows] = useState(null)
  const [show, setShow] = useState('OPEN')
  const [busy, setBusy] = useState(0)
  const load = useCallback(() => {
    setRows(null)
    contPlanAPI.periods({ ...(grid ? { grid } : {}), ...(mc ? { maj_cat: mc } : {}) })
      .then(r => setRows(r.data.data)).catch(e => { toast.error(e?.response?.data?.detail || 'Could not read the dated changes'); setRows([]) })
  }, [grid, mc])
  useEffect(() => { load() }, [load])
  const n = (s) => (rows || []).filter(r => r.STATUS === s).length
  const shown = useMemo(() => (rows || []).filter(r => show === 'ALL'
    || (show === 'OPEN' ? ['PENDING', 'ACTIVE'].includes(r.STATUS) : show === 'ENDED' ? !['PENDING', 'ACTIVE'].includes(r.STATUS) : r.STATUS === show)), [rows, show])
  const stop = async (p) => {
    setBusy(p.ID)
    try {
      const r = await contPlanAPI.cancelPeriod(p.ID)
      toast.success(r.data.message)
      load()
    } catch (e) {
      toast.error(e?.response?.data?.detail || 'Could not do that', { duration: 7000 })
    } finally {
      setBusy(0)
    }
  }
  const cols = [
    { key: 'REQ_ID', label: 'REQUEST', render: r => <button onClick={e => { e.stopPropagation(); setQ({ req: String(r.REQ_ID) }) }} className="font-semibold text-indigo-700 hover:underline">REQ-{r.REQ_ID}</button> },
    { key: 'GRID', label: 'GRID' },
    { key: 'ST_CD', label: 'ST_CD', render: r => <span className="font-semibold">{r.ST_CD}</span> },
    { key: 'MAJ_CAT', label: 'MAJ_CAT' },
    { key: 'VALID_FROM', label: 'FROM' },
    { key: 'VALID_TO', label: 'TO', value: r => r.VALID_TO || 'no end' },
    { key: 'STATUS', label: 'STATUS', value: r => PERIOD_TEXT[r.STATUS], render: r => <PeriodChip s={r.STATUS} /> },
    { key: 'CREATED_BY', label: 'MAKER', value: r => r.CREATED_NAME || r.CREATED_BY },
    { key: 'REMARKS', label: 'REMARKS', w: 220 },
    { key: 'STARTED_AT', label: 'STARTED' },
    { key: 'ENDED_AT', label: 'ENDED' },
    { key: 'NOTE', label: 'NOTE', w: 220 },
    ...(canEdit || canApprove ? [{ key: 'ACT', label: '', w: 90, value: () => '', render: r => {
      const cancel = r.STATUS === 'PENDING' && (canApprove || (canEdit && r.CREATED_BY === me))
      const end = r.STATUS === 'ACTIVE' && canApprove
      if (!cancel && !end) return null
      return (
        <button disabled={!!busy} onClick={e => { e.stopPropagation(); stop(r) }}
          title={end ? 'End it now: the plan it replaced comes back (if the plan still holds this change)' : 'Cancel it: it never starts'}
          className="flex items-center gap-1 text-rose-700 hover:underline disabled:opacity-40">
          {busy === r.ID ? <Loader2 size={11} className="animate-spin" /> : end ? <StopCircle size={11} /> : <Ban size={11} />} {end ? 'End now' : 'Cancel'}
        </button>
      )
    } }] : []),
  ]
  return (
    <div className="space-y-2">
      <div className="flex flex-wrap items-center gap-2 text-xs">
        <select value={grid} onChange={e => setQ({ grid: e.target.value })} className="border border-gray-300 rounded px-1.5 py-1">
          <option value="">Every grid</option>
          {grids.map(g => <option key={g.GRID} value={g.GRID}>{g.GRID}</option>)}
        </select>
        <input value={mc} onChange={e => setQ({ mc: e.target.value.toUpperCase() })} placeholder="MAJ_CAT" className="border border-gray-300 rounded px-2 py-1 w-40" />
        <select value={show} onChange={e => setShow(e.target.value)} className="border border-gray-300 rounded px-1.5 py-1">
          {Object.entries(SHOW).map(([k, t]) => <option key={k} value={k}>{t}</option>)}
        </select>
        <div className="flex-1" />
        <button onClick={load} className="flex items-center gap-1 px-3 py-1.5 border border-gray-300 rounded hover:bg-gray-50"><RefreshCw size={13} /> Re-read</button>
      </div>
      {rows && (
        <div className="flex flex-wrap gap-2">
          <Kpi label="Running" value={fmt(n('ACTIVE'))} tone="text-indigo-700" sub="the plan for the period is in the table" active={show === 'ACTIVE'} onClick={() => setShow(s => (s === 'ACTIVE' ? 'OPEN' : 'ACTIVE'))} />
          <Kpi label="Not started" value={fmt(n('PENDING'))} tone="text-sky-700" sub="written on their From date" active={show === 'PENDING'} onClick={() => setShow(s => (s === 'PENDING' ? 'OPEN' : 'PENDING'))} />
          <Kpi label="Old plan back" value={fmt(n('PUT_BACK'))} tone="text-emerald-700" sub="ended, the replaced plan restored" />
          <Kpi label="Left as it was" value={fmt(n('SKIPPED'))} tone="text-amber-700" sub="the plan changed during the period" />
        </div>
      )}
      <div className="text-[11px] text-gray-500 max-w-5xl">A dated change writes its plan on the From date and, the day after the To date, puts back the plan it replaced — unless the plan was changed in between, then it is left as it is. The 5-minute job, every Listing run and Grid Builder Run All start and end them. A change for good waits until a running dated change on the same plan ends.</div>
      {!rows ? <div className="flex items-center justify-center gap-2 text-sm text-gray-500 py-8"><Loader2 size={16} className="animate-spin" /> Reading…</div> : (
        <GhTable id="dated" prefsPrefix={PREFS} exportPage={PAGE} wrapHeader compact rows={shown} columns={cols}
          rowKey={r => r.ID} onRowClick={r => setQ({ req: String(r.REQ_ID) })} maxHeight="60vh" csvName="cont_plan_dated_changes"
          rowClass={r => (r.STATUS === 'ACTIVE' ? 'bg-indigo-50/40' : '')}
          emptyText={show === 'OPEN' ? 'No dated change is waiting or running.' : 'No dated changes.'} />
      )}
    </div>
  )
}

// ── History ──────────────────────────────────────────────────────────────────
const EVENT_TEXT = { APPLY: 'Applied', PERIOD_START: 'Dated change started', PERIOD_END: 'Dated change ended' }

function HistoryTab({ grids, grid, mc, setQ }) {
  const [rows, setRows] = useState(null)
  const [st, setSt] = useState('')
  const load = useCallback(() => {
    setRows(null)
    contPlanAPI.history({ ...(grid ? { grid } : {}), ...(mc ? { maj_cat: mc } : {}), ...(st ? { st_cd: st } : {}) })
      .then(r => setRows(r.data.data)).catch(e => { toast.error(e?.response?.data?.detail || 'Could not read the history'); setRows([]) })
  }, [grid, mc, st])
  useEffect(() => { load() }, [load])
  const cols = [
    { key: 'AT', label: 'WHEN' },
    { key: 'REQ_ID', label: 'REQUEST', render: r => (r.REQ_ID ? <button onClick={() => setQ({ req: String(r.REQ_ID) })} className="text-indigo-700 hover:underline">REQ-{r.REQ_ID}</button> : '') },
    { key: 'EVENT', label: 'EVENT', value: r => EVENT_TEXT[r.EVENT] || r.EVENT },
    { key: 'GRID', label: 'GRID' },
    { key: 'ST_CD', label: 'ST_CD' },
    { key: 'MAJ_CAT', label: 'MAJ_CAT' },
    { key: 'VALUE', label: 'VALUE' },
    { key: 'FROM_CONT', label: 'FROM', align: 'right', render: r => (r.FROM_CONT == null ? <span className="text-gray-400">none</span> : pctx(r.FROM_CONT, 0)) },
    { key: 'TO_CONT', label: 'TO', align: 'right', render: r => <b>{pctx(r.TO_CONT, 0)}</b> },
    { key: 'MADE_BY', label: 'MADE BY' },
    { key: 'APPROVED_BY', label: 'APPROVED BY' },
    { key: 'REMARKS', label: 'REMARKS', w: 260 },
  ]
  return (
    <div className="space-y-2">
      <div className="flex flex-wrap items-center gap-2 text-xs">
        <select value={grid} onChange={e => setQ({ grid: e.target.value })} className="border border-gray-300 rounded px-1.5 py-1">
          <option value="">Every grid</option>
          {grids.map(g => <option key={g.GRID} value={g.GRID}>{g.GRID}</option>)}
        </select>
        <input value={mc} onChange={e => setQ({ mc: e.target.value.toUpperCase() })} placeholder="MAJ_CAT" className="border border-gray-300 rounded px-2 py-1 w-40" />
        <input value={st} onChange={e => setSt(e.target.value.toUpperCase())} placeholder="Store (ST_CD or CO)" className="border border-gray-300 rounded px-2 py-1 w-40" />
        <span className="text-gray-500">Every value an approved request wrote, and every dated change starting or ending. Changes made by upload in Data Management are not here.</span>
      </div>
      {!rows ? <div className="flex items-center justify-center gap-2 text-sm text-gray-500 py-8"><Loader2 size={16} className="animate-spin" /> Reading…</div> : (
        <GhTable id="history" prefsPrefix={PREFS} exportPage={PAGE} wrapHeader compact rows={rows} columns={cols}
          rowKey={r => r.ID} maxHeight="65vh" csvName="cont_plan_history" emptyText="No approved changes yet." />
      )}
    </div>
  )
}

// ── Who approves (read-only: Settings › Approvals) ───────────────────────────
function LevelsTab({ canSettings }) {
  return (
    <WhoApproves load={contPlanAPI.levels} module="CONT_PLAN" scopeWord="grid" page={PAGE} prefsPrefix={PREFS}
      csvName="cont_plan_who_approves" canSettings={canSettings}
      rightText={<>Approvers need the <b>Approve / return / reject</b> right and a data scope over the request's stores and MAJ_CATs; someone whose scope holds only part approves that part.</>} />
  )
}
