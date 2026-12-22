/**
 * FA & CONS › Allocation. A run makes a DRAFT session: need = MBQ − store stock − open FA/CONS pending,
 * from the stock run in use (asks first when it is old or a pool is empty), whole packs by the rule in
 * Rules, older stores first; narrowed to stores / MAJ_CATs / RDCs (SN 202-204). The ref lines split into
 * actual articles (FA most stock first, CONS least first — SN 201); a split must add up to its line.
 * Submit → a person with "Approve session" approves, the maker too when they hold it (lines go to Pending) or rejects (SN 206/208/215);
 * a rejected session is closed like a cancelled one (2026-11-30) — no Submit / Cancel / split edit; run again;
 * approval waits while the session has manual-add requests open (SN 214). Tables: GhTable (Table Standard).
 */
import { useEffect, useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import { Play, RefreshCw, Layers, Store, Boxes, X, AlertTriangle, Send, CheckCircle2, XCircle, Ban, Settings2, Save, Filter, History } from 'lucide-react'
import toast from 'react-hot-toast'
import { faConsAPI } from '@/services/api'
import SearchSelect from '@/components/filters/SearchSelect'
import { FcModal as Modal, FcHeader, Segmented, LoadError, errText } from '@/components/facons/FcUi'
import useAuthStore from '@/store/authStore'
import { C } from '@/theme/colors'
import { fmtDateTime } from '@/utils/istTime'
import { GhTable, Kpi, Fig } from '@/components/reports/GhTable'
import { fmtDay, ageTone } from '@/components/facons/stockAge'
import StockAgeNotice, { useStockFreshness } from '@/components/facons/StockAgeNotice'

const PAGE = 'PAGE_FA_ALLOCATION'
const PREFS = 'faConsAlloc.table.'
const STREAMS = [{ key: 'ALL', label: 'All', icon: Layers }, { key: 'FA', label: 'FA', icon: Store }, { key: 'CONS', label: 'CONS', icon: Boxes }]
const SCOPES = [{ key: 'UPC', label: 'UPC' }, { key: 'OLD', label: 'Old' }, { key: 'ALL', label: 'All' }]
const num = v => (v == null ? 0 : Math.round(+v).toLocaleString('en-IN'))
const fmtDT = iso => fmtDateTime(iso, { seconds: false, fallback: '' })
const STATUS = {
  DRAFT: { label: 'Draft', cls: 'bg-gray-100 text-gray-700', tip: 'Run done — check it, fix splits, then Submit' },
  SUBMITTED: { label: 'Submitted', cls: 'bg-amber-100 text-amber-800', tip: 'Waiting for approval' },
  APPROVED: { label: 'Approved', cls: 'bg-green-100 text-green-800', tip: 'Lines are in Pending Allocation (Reconciliation, type FA / CONS)' },
  REJECTED: { label: 'Rejected', cls: 'bg-red-100 text-red-700', tip: 'Turned down — closed, nothing goes to Pending. Run the allocation again to send.' },
  CANCELLED: { label: 'Cancelled', cls: 'bg-gray-50 text-gray-400', tip: 'Not going to Pending' },
}
// still open: Submit (draft), Cancel, split edit, manual-add requests. Rejected / Cancelled / Approved are closed.
// A session is shown as FACONS-<n> — the SESSION_ID its lines carry in Pending Allocation / Reconciliation (2026-11-30).
const sessCode = id => `FACONS-${id}`
const streamsOf = s => (!s || s === 'ALL' ? ['FA', 'CONS'] : [s])
const OPEN_STATUSES = ['DRAFT', 'SUBMITTED']
const RULE_TEXT = {
  NEAREST: 'Nearest pack (half a pack or more = one more pack)', UP: 'Up (any part of a pack = a whole pack)', DOWN: 'Down (whole packs only)',
  STOCK_DESC: 'Most warehouse stock first', STOCK_ASC: 'Least warehouse stock first',
}

// Manual override: pick actual articles for a ref line; the split must add up to the line (FC-10)
function ArticleModal({ sessionId, refRow, onClose, onSaved, canEdit }) {
  const [data, setData] = useState(null)
  const [items, setItems] = useState([])
  const [saving, setSaving] = useState(false)
  const [hideEmpty, setHideEmpty] = useState(true)
  const [err, setErr] = useState(null)           // the articles failed: said (it showed "No articles" and 0 / 0 before)
  const load = () => {
    setErr(null); setData(null)
    faConsAPI.allocArticles(sessionId, refRow.id).then(({ data: d }) => {
      setData(d.data); setItems((d.data?.items || []).map(x => ({ ...x })))
    }).catch(e => { setErr(errText(e)); setData({ ref: {}, items: [] }) })
  }
  useEffect(load, [sessionId, refRow])   // eslint-disable-line react-hooks/exhaustive-deps
  // whole units only (user 2026-11-30): a typed 119.4 becomes 119
  const setQty = (art, v) => setItems(list => list.map(x => (x.article_number === art ? { ...x, qty: v === '' ? '' : Math.max(0, Math.round(+v || 0)) } : x)))
  const total = items.reduce((n, x) => n + (+x.qty || 0), 0)
  const target = data?.ref?.alloc_qty ?? 0
  const ok = Math.abs(total - target) < 0.0005
  const emptyCount = items.filter(x => !(x.avail_stock > 0) && !(+x.qty > 0)).length
  const shown = items.filter(x => !(hideEmpty && !(x.avail_stock > 0) && !(+x.qty > 0)))
  const save = async () => {
    setSaving(true)
    try {
      const { data: r } = await faConsAPI.allocSaveArticles(sessionId, refRow.id, items.filter(x => +x.qty > 0))
      toast.success(r.message || 'Saved'); onSaved?.(); onClose()
    } catch (e) { toast.error(e.response?.data?.detail || 'Save failed') } finally { setSaving(false) }
  }
  const td = { padding: '4px 8px', fontSize: 11, borderTop: `1px solid ${C.cardBorder}`, whiteSpace: 'nowrap' }
  return (
    <Modal width={720} busy={saving} onClose={onClose}
      title={<>Articles · <span className="font-mono">{refRow.st_cd}</span> / <span className="font-mono">{refRow.ref_art}</span>
        <span className="font-normal text-gray-500"> — split {num(target)} into actual articles</span></>}>
      {err !== null && <LoadError what="The articles of this line" why={err} onRetry={load} />}
      <div className="flex items-center gap-2 flex-wrap">
        <span style={{ fontSize: 11, color: ok ? C.green : C.red, fontWeight: 700 }}>Assigned {num(total)} / {num(target)}{ok ? ' ✓' : ' — must be equal to save'}</span>
        {emptyCount > 0 && <button onClick={() => setHideEmpty(v => !v)} className="btn-secondary btn-sm">{hideEmpty ? `Show 0-stock (${emptyCount})` : 'Hide 0-stock'}</button>}
        <span className="text-gray-400 ml-auto">{shown.length} of {items.length} articles</span>
      </div>
      {data === null ? <div className="p-5 text-center text-gray-400">Loading…</div> : (
        <GhTable id="articles" prefsPrefix={PREFS} exportPage={PAGE} displayFrom="lines" slim maxHeight="55vh" rows={shown}
          rowKey={x => x.article_number} csvName={`facons_alloc_${refRow.st_cd}_${refRow.ref_art}_articles`} emptyText="No articles"
          columns={[
            { key: 'article_number', label: 'ARTICLE', cls: 'font-mono' },
            { key: 'sz', label: 'SZ' },
            { key: 'clr', label: 'CLR' },
            { key: 'avail_stock', label: 'FREE WAREHOUSE STOCK', align: 'right', tip: 'Warehouse stock of the article on this RDC, less what open pending already holds' },
            { key: 'qty', label: 'QTY', align: 'right', nofilter: true, value: x => +x.qty || 0, render: x => (
              <input type="number" min="0" step="1" value={x.qty} onChange={e => setQty(x.article_number, e.target.value)} disabled={!canEdit}
                className="input !py-0.5 !text-[11px]" style={{ width: 80, textAlign: 'right' }} />) },
          ]}
          totals={rows => ({ article_number: 'TOTAL', avail_stock: rows.reduce((n, x) => n + (+x.avail_stock || 0), 0), qty: rows.reduce((n, x) => n + (+x.qty || 0), 0) })} />)}
      <div className="flex justify-end gap-2">
        <button onClick={onClose} disabled={saving} className="btn-secondary btn-sm">Cancel</button>
        {canEdit && <button onClick={save} disabled={saving || !ok} className="btn-primary btn-sm">{saving ? 'Saving…' : 'Save split'}</button>}
      </div>
    </Modal>
  )
}

function RulesPanel({ canSet, onSaved }) {
  const [s, setS] = useState(null)
  const [edit, setEdit] = useState({})
  const [saving, setSaving] = useState(false)
  const [err, setErr] = useState(null)           // the rules failed: said (the panel used to vanish)
  const load = () => faConsAPI.settings().then(({ data }) => { setS(data.data); setEdit({}); setErr(null) }).catch(e => { setS(null); setErr(errText(e)) })
  useEffect(() => { load() }, [])
  if (err !== null) return <LoadError what="The allocation rules" why={err} onRetry={load} />
  if (!s) return null
  const v = k => edit[k] ?? s.values[k]
  const changed = Object.keys(edit).filter(k => String(edit[k]) !== String(s.values[k]))
  const save = async () => {
    setSaving(true)
    try {
      await faConsAPI.saveSettings(Object.fromEntries(changed.map(k => [k, edit[k]])))
      toast.success('Rules saved'); load(); onSaved?.()
    } catch (e) { toast.error(e.response?.data?.detail || 'Save failed') } finally { setSaving(false) }
  }
  const sel = (k) => (
    <select className="input !py-0.5 !text-[11px] !w-auto" value={v(k)} disabled={!canSet} onChange={e => setEdit(x => ({ ...x, [k]: e.target.value }))}>
      {s.defs[k].choices.map(c => <option key={c} value={c}>{RULE_TEXT[c] || c}</option>)}
    </select>
  )
  return (
    <div className="card p-3 text-[11px] text-gray-700 flex flex-wrap items-end gap-4">
      <div className="font-semibold text-gray-900 flex items-center gap-1"><Settings2 size={14} /> Rules</div>
      <label className="space-y-0.5"><div className="text-gray-500">Pack rounding</div>{sel('pack_rounding')}</label>
      <label className="space-y-0.5"><div className="text-gray-500">FA article split</div>{sel('split_order_FA')}</label>
      <label className="space-y-0.5"><div className="text-gray-500">CONS article split</div>{sel('split_order_CONS')}</label>
      <label className="space-y-0.5"><div className="text-gray-500">Ask when stock is older than (days)</div>
        <input type="number" min={0} max={60} className="input !py-0.5 !text-[11px] !w-20" value={v('stock_max_age_days')} disabled={!canSet}
          onChange={e => setEdit(x => ({ ...x, stock_max_age_days: e.target.value }))} /></label>
      <label className="space-y-0.5" title="A UPC (not opened) store gets CONS only from this many days before its opening date (store master OP_DT). A store can have its own days on the FA & CONS Store Master; opened stores are not held back.">
        <div className="text-gray-500">CONS from (days before opening)</div>
        <input type="number" min={0} max={365} className="input !py-0.5 !text-[11px] !w-20" value={v('cons_days_before_open')} disabled={!canSet}
          onChange={e => setEdit(x => ({ ...x, cons_days_before_open: e.target.value }))} /></label>
      {canSet && changed.length > 0 && <button onClick={save} disabled={saving} className="btn-primary btn-sm flex items-center gap-1"><Save size={12} /> Save rules</button>}
      {!canSet && <span className="text-gray-400">Changing them needs “Change rules” on Allocation (Settings › Roles).</span>}
    </div>
  )
}

export default function FaConsAllocPage() {
  const can = useAuthStore(s => s.can)
  const canRun = can(PAGE, 'RUN')
  const canEdit = can(PAGE, 'EDIT')
  const canApprove = can(PAGE, 'APPROVE')
  const canSet = can(PAGE, 'SETTINGS')
  const canExport = can(PAGE, 'EXPORT')
  const [stream, setStream] = useState('ALL')
  const [scope, setScope] = useState('UPC')
  const [opts, setOpts] = useState(null)
  const [showRules, setShowRules] = useState(false)
  const [pick, setPick] = useState({ stores: [], maj_cats: [], rdcs: [] })
  // Store / MAJ_CAT / RDC pickers as on Listing (user 2026-11-30: "selection of store and maj_cat as like listing
  // page with searchable feature"): search code, name, RDC or status; paste a list; one click picks a whole RDC / status
  const setPicked = key => upd => setPick(p => ({ ...p, [key]: typeof upd === 'function' ? upd(p[key]) : upd }))
  const pickers = useMemo(() => {
    const st = opts?.stores || []
    const groups = {}
    st.forEach(s => [['RDC', s.rdc], ['STATUS', s.status]].forEach(([kind, code]) => {
      if (!code) return
      const k = `${kind}:${code}`
      ;(groups[k] = groups[k] || { kind, code, stores: [] }).stores.push(s.st_cd)
    }))
    const mcGroups = {}
    ;(opts?.maj_cats || []).forEach(m => {            // the family before the '-' (CO_CARRY_BAG-PAPER → CO_CARRY_BAG)
      const fam = String(m.maj_cat || '').split('-')[0]
      if (fam && fam !== m.maj_cat) ((mcGroups[fam] = mcGroups[fam] || { kind: 'FAMILY', code: fam, stores: [] }).stores.push(m.maj_cat))
    })
    return {
      stores: st.map(s => s.st_cd),
      storeNames: Object.fromEntries(st.map(s => [s.st_cd, s.st_nm || ''])),
      storeExtra: Object.fromEntries(st.map(s => [s.st_cd, [s.rdc, s.status].filter(Boolean).join(' ')])),
      storeGroups: Object.values(groups),
      majCats: (opts?.maj_cats || []).map(m => m.maj_cat),
      majCatLabels: Object.fromEntries((opts?.maj_cats || []).map(m => [m.maj_cat, `${m.stores} store(s)`])),
      majCatGroups: Object.values(mcGroups).filter(g => g.stores.length > 1),
      rdcs: (opts?.rdcs || []).map(r => r.rdc),
      rdcLabels: Object.fromEntries((opts?.rdcs || []).map(r => [r.rdc, `${r.stores} store(s)`])),
    }
  }, [opts])
  const [running, setRunning] = useState(false)
  const [stockAsk, setStockAsk] = useState(null)       // checks from a 409 STOCK_CHECK
  const [fresh] = useStockFreshness()                  // stock older than day-1: is a Calculate needed?
  const [sessions, setSessions] = useState([])
  const [sessionId, setSessionId] = useState(null)
  const [rows, setRows] = useState([])
  const [rdcRows, setRdcRows] = useState([])
  const [view, setView] = useState('lines')
  const [loading, setLoading] = useState(false)
  const [artRef, setArtRef] = useState(null)
  // parking mode (ALC_MULTI_PARKED), like APP / GM Listing: single-parked = no new run while a session of this stream
  // is open. Open sessions come from the session list so the state follows every approve / reject / cancel at once.
  const park = opts?.parking
  const parkOpen = useMemo(() => sessions.filter(x => OPEN_STATUSES.includes(x.status)
    && streamsOf(x.stream).some(t => streamsOf(stream).includes(t))).map(x => ({ code: sessCode(x.id), status: x.status })),
  [sessions, stream])
  const parkBlocked = !!park && !park.multi && parkOpen.length > 0
  const [dlg, setDlg] = useState(null)                 // { kind: reject|cancel|approve }
  const [leftOut, setLeftOut] = useState(null)         // the stores a session's run left out (Store Master rule)
  // the session list sends only the count; the stores come when the window opens (2026-11-30 speed review)
  const openLeftOut = sess => faConsAPI.allocLeftOut(sess.id)
    .then(({ data }) => setLeftOut({ ...sess, selection: { ...(sess.selection || {}), ...(data.data || {}) } }))
    .catch(e => toast.error(errText(e) || 'The left-out stores could not be loaded'))
  const [note, setNote] = useState('')
  const [busy, setBusy] = useState(false)

  // a failed read is said on the page (the stock cards / session list used to vanish or stay empty without a word)
  const [loadErr, setLoadErr] = useState({})
  const loadOpts = () => faConsAPI.allocOptions(stream, scope).then(({ data }) => { setOpts(data.data); setLoadErr(x => ({ ...x, opts: undefined })) })
    .catch(e => { setOpts(null); setLoadErr(x => ({ ...x, opts: errText(e) })) })
  const loadSessions = async () => {
    try { const { data } = await faConsAPI.allocSessions(); setSessions(data.data?.items || []); setLoadErr(x => ({ ...x, sessions: undefined })) }
    catch (e) { setLoadErr(x => ({ ...x, sessions: errText(e) })) }
  }
  const loadResults = async (sid) => {
    if (!sid) { setRows([]); setRdcRows([]); return }
    setLoading(true)
    try {
      const [a, b] = await Promise.all([faConsAPI.allocResults(sid), faConsAPI.allocRdcSummary(sid)])
      setRows(a.data.data?.items || []); setRdcRows(b.data.data?.items || [])
    } catch (e) { toast.error(e.response?.data?.detail || 'Failed to load results') } finally { setLoading(false) }
  }
  useEffect(() => { loadSessions() }, [])
  useEffect(() => { loadOpts() }, [stream, scope])   // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { loadResults(sessionId) }, [sessionId])

  const run = async (allow = false) => {
    setRunning(true); setStockAsk(null)
    try {
      const { data } = await faConsAPI.allocRun({ stream, store_scope: scope, ...pick, allow_old_stock: allow })
      toast.success(data.message || 'Allocation done')
      await loadSessions(); setSessionId(data.data?.session_id ?? null); setView('lines')
    } catch (e) {
      const d = e.response?.data?.detail
      if (e.response?.status === 409 && d?.code === 'STOCK_CHECK') setStockAsk(d.checks || [])
      else toast.error(typeof d === 'string' ? d : (d?.message || 'Allocation failed'))
    } finally { setRunning(false) }
  }

  const cur = sessions.find(s => s.id === sessionId)
  const act = async (kind) => {
    setBusy(true)
    try {
      let r
      if (kind === 'submit') r = await faConsAPI.allocSubmit(sessionId)
      else if (kind === 'approve') r = await faConsAPI.allocDecide(sessionId, 'APPROVE', note)
      else if (kind === 'reject') r = await faConsAPI.allocDecide(sessionId, 'REJECT', note)
      else if (kind === 'cancel') r = await faConsAPI.allocCancel(sessionId, note)
      toast.success(r?.data?.message || 'Done'); setDlg(null); setNote(''); loadSessions(); loadResults(sessionId)
    } catch (e) { toast.error(e.response?.data?.detail || 'Failed') } finally { setBusy(false) }
  }

  const lineCols = useMemo(() => [
    { key: 'priority', label: '#', align: 'right', tip: 'Store order — older stores (opening date) first' },
    { key: 'stream', label: 'STREAM' },
    { key: 'st_cd', label: 'STORE', cls: 'font-mono' },
    { key: 'rdc', label: 'RDC' },
    { key: 'ref_art', label: 'REF ARTICLE', cls: 'font-mono' },
    { key: 'ref_art_desc', label: 'DESCRIPTION' },
    { key: 'maj_cat', label: 'MAJ_CAT' },
    { key: 'mbq', label: 'MBQ', align: 'right' },
    { key: 'store_stock', label: 'STORE STK', align: 'right', tip: 'Store stock in the stock run in use' },
    { key: 'open_pending', label: 'OPEN PENDING', align: 'right', tip: 'FA / CONS pending still open for this store × ref when the run was made — taken off the need' },
    { key: 'required', label: 'REQUIRED', align: 'right', tip: 'MBQ − store stock − open pending' },
    { key: 'pack_sz', label: 'PACK', align: 'right' },
    { key: 'alloc_qty', label: 'ALLOC QTY', align: 'right', render: r => <b className={r.alloc_qty > r.required ? 'text-amber-700' : 'text-green-700'} title={r.alloc_qty > r.required ? 'More than required (pack rounding)' : undefined}><Fig v={r.alloc_qty} /></b> },
    { key: 'article_qty', label: 'SPLIT QTY', align: 'right', tip: 'Units split into actual articles — must equal ALLOC QTY',
      render: r => <span className={Math.abs((r.article_qty || 0) - r.alloc_qty) > 0.0005 ? 'text-red-600 font-semibold' : ''}><Fig v={r.article_qty} /></span> },
    { key: 'n_articles', label: 'ARTICLES', align: 'right', nofilter: true, noexport: true, value: r => r.n_articles || 0,
      render: r => (
        <button onClick={() => setArtRef(r)} title="Split into actual articles / manual override" className="inline-flex items-center gap-1 text-primary-700 hover:underline">
          <Boxes size={11} /> {r.n_articles || 0}{r.manual ? ' · M' : ''}
        </button>) },
  ], [])
  const rdcCols = useMemo(() => [
    { key: 'stream', label: 'STREAM' },
    { key: 'rdc', label: 'RDC' },
    { key: 'ref_art', label: 'REF ARTICLE', cls: 'font-mono' },
    { key: 'ref_art_desc', label: 'DESCRIPTION' },
    { key: 'maj_cat', label: 'MAJ_CAT' },
    { key: 'stores', label: 'STORES', align: 'right' },
    { key: 'required', label: 'REQUIRED', align: 'right' },
    { key: 'open_pending', label: 'OPEN PENDING', align: 'right' },
    { key: 'alloc_qty', label: 'ALLOC QTY', align: 'right' },
    { key: 'articles', label: 'ACTUAL ARTICLES', align: 'right' },
    { key: 'article_qty', label: 'SPLIT QTY', align: 'right' },
  ], [])
  const sessCols = useMemo(() => [
    { key: 'id', label: 'SESSION', value: r => sessCode(r.id), sortValue: r => r.id, render: r => <button onClick={() => setSessionId(r.id)} className="font-mono text-primary-700 hover:underline">{sessCode(r.id)}</button> },
    { key: 'status', label: 'STATUS', value: r => STATUS[r.status]?.label || r.status,
      render: r => <span className={`text-[11px] px-1.5 py-0.5 rounded ${STATUS[r.status]?.cls || ''}`} title={STATUS[r.status]?.tip}>{STATUS[r.status]?.label || r.status}</span> },
    { key: 'stream', label: 'STREAM' },
    { key: 'store_scope', label: 'STORES' },
    { key: 'narrowed', label: 'NARROWED TO', value: r => {
      const s = r.selection || {}
      return [s.stores && `${s.stores.length} store(s)`, s.maj_cats && `${s.maj_cats.length} MAJ_CAT(s)`, s.rdcs && `RDC ${s.rdcs.join(', ')}`].filter(Boolean).join(' · ')
    } },
    { key: 'n_stores', label: 'STORES SENT', align: 'right' },
    { key: 'n_ref', label: 'REF LINES', align: 'right' },
    { key: 'n_units', label: 'UNITS', align: 'right' },
    { key: 'pend_deducted', label: 'PENDING TAKEN OFF', align: 'right', tip: 'Need already covered by open FA / CONS pending' },
    { key: 'stock_runs', label: 'STOCK RUNS' },
    { key: 'rounding', label: 'ROUNDING' },
    { key: 'created_by', label: 'BY' },
    { key: 'created_at', label: 'RUN (IST)', value: r => fmtDT(r.created_at) },
    { key: 'decided', label: 'DECIDED', value: r => (r.decided_by ? `${r.decided_by} · ${fmtDT(r.decided_at)}` : '') },
    { key: 'decision_note', label: 'NOTE', wrap: true },
  ], [])

  // open (actionable) sessions in the list; the closed ones in History — a click there shows the session and closes it
  const [histOpen, setHistOpen] = useState(false)
  const openSessions = useMemo(() => sessions.filter(x => OPEN_STATUSES.includes(x.status)), [sessions])
  const closedSessions = useMemo(() => sessions.filter(x => !OPEN_STATUSES.includes(x.status)), [sessions])
  const histCols = useMemo(() => sessCols.map(c => (c.key !== 'id' ? c : {
    ...c, render: r => <button onClick={() => { setSessionId(r.id); setHistOpen(false) }} className="font-mono text-primary-700 hover:underline">{sessCode(r.id)}</button>,
  })), [sessCols])
  const totUnits = rows.reduce((n, r) => n + (+r.alloc_qty || 0), 0)
  const totReq = rows.reduce((n, r) => n + (+r.required || 0), 0)
  const badSplit = rows.filter(r => Math.abs((r.article_qty || 0) - r.alloc_qty) > 0.0005).length
  const over = rows.filter(r => r.alloc_qty > r.required).length
  // a count opens its rows (Table Standard 7.7): Above required / Split ≠ line filter the lines table
  const [tile, setTile] = useState(null)
  const TILE = { over: ['Above required', r => r.alloc_qty > r.required], split: ['Split ≠ line', r => Math.abs((r.article_qty || 0) - r.alloc_qty) > 0.0005] }
  const shownRows = tile && TILE[tile] ? rows.filter(TILE[tile][1]) : rows
  useEffect(() => { setTile(null) }, [sessionId])
  const user = useAuthStore(s => s.user)
  const roles = useAuthStore(s => s.roles)
  const isAdmin = (roles || []).some(r => r === 'ADMIN' || r === 'SUPER_ADMIN')
  const me = user?.username
  const mine = cur && me && String(cur.submitted_by || cur.created_by || '').toLowerCase() === String(me).toLowerCase()

  return (
    <div className="p-4 space-y-3">
      <FcHeader title="Allocation" right={<>
        <Segmented options={STREAMS} value={stream} onChange={setStream} />
        <Segmented options={SCOPES} value={scope} onChange={setScope} tone="dark"
          title="Store status from the store master, for the stores of the FA & CONS Store Master (ACTIVE 1, CONS from its days before opening)" />
      </>}>
        CENTRAL reference articles; need = MBQ − store stock − open FA / CONS pending; sent from the warehouse pool of the store’s RDC
        (less what is already promised), in whole packs, older stores first. A run is a draft: check it, split into actual articles,
        submit — a person with Approve session approves it (their own run too; then every Admin is told), and only then do the
        lines go to Pending Allocation (session FACONS-&lt;n&gt;).
      </FcHeader>
      {loadErr.opts !== undefined && <LoadError what="The stock and store choices for a run" why={loadErr.opts} onRetry={loadOpts} />}
      {loadErr.sessions !== undefined && <LoadError what="The session list" why={loadErr.sessions} onRetry={loadSessions} />}

      {/* the stock each stream will use (FC-03) */}
      {opts && (
        <div className="flex flex-wrap gap-2">
          {opts.stock.map(ch => (
            <div key={ch.stream} className={`rounded-lg border px-3 py-1.5 text-[11px] flex flex-wrap items-center gap-x-3 ${ch.problems.length ? 'border-amber-300 bg-amber-50' : 'border-gray-200 bg-white'}`}>
              <b>{ch.stream} stock</b>
              {ch.sequence_id ? <>
                <span>run #{ch.sequence_id} · {fmtDay(ch.store_date)} <span className={ageTone(ch.age_days)}>({ch.age_days} day{ch.age_days === 1 ? '' : 's'} old)</span></span>
                <span>pool rows {num(ch.msa_rows)}</span>
              </> : <span className="text-red-600">no run</span>}
              {ch.problems.length > 0 && <span className="text-amber-800 inline-flex items-center gap-1"><AlertTriangle size={12} /> {ch.problems.length} to check</span>}
              <Link to={`/fa-cons/stock?stream=${ch.stream}`} className="text-primary-700 hover:underline">Stock &amp; MSA</Link>
            </div>
          ))}
        </div>
      )}
      {opts && <StockAgeNotice streams={opts.stock.map(ch => ch.stream)} fresh={fresh} link />}

      {opts && (
        <div style={{ background: C.statBg, border: `1px solid ${C.cardBorder}`, borderRadius: 12, padding: 10 }}>
          <div style={{ fontSize: 10, fontWeight: 700, letterSpacing: 0.6, textTransform: 'uppercase', color: C.primary, marginBottom: 8, display: 'flex', alignItems: 'center', gap: 5 }}>
            <Filter size={11} color={C.primary} /> Scope <span style={{ fontWeight: 400, textTransform: 'none', letterSpacing: 0, color: C.textMuted }}>— nothing picked = all</span>
          </div>
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(220px, 1fr))', gap: 10 }}>
            <SearchSelect label="Select Store" items={pickers.stores} labels={pickers.storeNames} extra={pickers.storeExtra}
              groups={pickers.storeGroups} selected={pick.stores} setSelected={setPicked('stores')}
              placeholder="Search store, name, RDC or status (UPC / OLD)…" />
            <SearchSelect label="Select MAJ_CAT" items={pickers.majCats} labels={pickers.majCatLabels} groups={pickers.majCatGroups}
              unit="MAJ_CATs" selected={pick.maj_cats} setSelected={setPicked('maj_cats')} placeholder="Search MAJ_CAT or paste a list…" />
            <SearchSelect label="Select RDC" items={pickers.rdcs} labels={pickers.rdcLabels} unit="RDCs"
              selected={pick.rdcs} setSelected={setPicked('rdcs')} placeholder="Search RDC…" />
          </div>
        </div>
      )}

      <div className="flex flex-wrap items-center gap-2">
        <button onClick={() => run(false)} disabled={running || !canRun || parkBlocked} className="btn-primary btn-sm flex items-center gap-1.5"
          title={!canRun ? "Needs 'Run / submit' on Allocation (Settings › Roles)"
            : parkBlocked ? `Single-parked: ${parkOpen.map(o => o.code).join(', ')} still open — approve, reject or cancel first` : undefined}>
          <Play size={14} className={running ? 'animate-pulse' : ''} /> {running ? 'Running…' : `Run ${stream} · ${scope}`}
        </button>
        {park && (
          <span className={`text-[11px] px-2 py-0.5 rounded border ${parkBlocked ? 'border-amber-300 bg-amber-50 text-amber-800' : 'border-gray-200 bg-white text-gray-600'}`}
            title={`Parking mode, the same switch as APP / GM Listing: Settings › Business Rules › ${park.rule}. `
              + (park.multi ? 'Multi-parked — several sessions may wait for approval side by side.'
                : 'Single-parked — a new run waits until the open session of this stream is approved, rejected or cancelled.')}>
            Parking: <b>{park.multi ? 'multi' : 'single'}</b>
            {parkOpen.length > 0 && <> · open {parkOpen.map(o => `${o.code} (${o.status.toLowerCase()})`).join(', ')}</>}
          </span>)}
        <button onClick={() => { loadSessions(); loadOpts(); loadResults(sessionId) }} className="btn-secondary btn-sm flex items-center gap-1.5"><RefreshCw size={14} className={loading ? 'animate-spin' : ''} /> Refresh</button>
        <button onClick={() => setShowRules(v => !v)} aria-expanded={showRules} className="btn-secondary btn-sm flex items-center gap-1.5"
          title={showRules ? 'Hide the rules' : 'Show the rules (pack rounding, article split, stock age, CONS days)'}>
          <Settings2 size={14} /> Rules {showRules ? '▴' : '▾'}</button>
        {!showRules && opts?.settings && (
          <span className="text-[11px] text-gray-500">{RULE_TEXT[opts.settings.pack_rounding] || opts.settings.pack_rounding} · FA {(RULE_TEXT[opts.settings.split_order_FA] || '').toLowerCase()} · CONS {(RULE_TEXT[opts.settings.split_order_CONS] || '').toLowerCase()} · CONS from {opts.settings.cons_days_before_open} days before opening</span>)}
      </div>

      {/* user 2026-12-01 "also hide rule": the rules sit behind a button — a short line says what is in force */}
      {showRules && <RulesPanel canSet={canSet} onSaved={loadOpts} />}

      {/* user 2026-12-01 "same thing as like mbq master dont show completed session. only actionable session visible":
          the list holds the open sessions (draft / submitted); approved, rejected and cancelled ones are in History */}
      <GhTable id="sessions" prefsPrefix={PREFS} exportPage={PAGE} rows={openSessions} columns={sessCols} rowKey={r => r.id}
        csvName="facons_alloc_sessions_open" stickyFirst compact maxHeight="30vh"
        toolbar={<>
          <span className="text-[11px] font-semibold text-gray-600">Open sessions</span>
          <button onClick={() => setHistOpen(true)} disabled={!closedSessions.length} title="Approved, rejected and cancelled sessions"
            className="btn-secondary btn-sm flex items-center gap-1"><History size={12} /> History ({closedSessions.length.toLocaleString('en-IN')})</button>
        </>}
        rowClass={r => (r.id === sessionId ? 'bg-primary-50' : '')}
        emptyText={sessions.length ? 'No open session — Run an allocation, or open History' : 'No sessions yet — Run an allocation'} />
      {histOpen && (
        <Modal width={1150} onClose={() => setHistOpen(false)} bodyClass="p-3 space-y-2" title="Allocation sessions · history (approved, rejected, cancelled)">
          <GhTable id="sessionsHistory" prefsPrefix={PREFS} exportPage={PAGE} displayFrom="sessions" slim rows={closedSessions} columns={histCols}
            rowKey={r => r.id} csvName="facons_alloc_sessions_history" maxHeight="65vh" defaultSort={{ key: 'id', dir: 'desc' }}
            emptyText="No closed sessions yet" />
          <div className="text-[11px] text-gray-500">Click a session to see its lines below the list (read only).</div>
        </Modal>)}

      {cur && (
        <div className="card p-3 space-y-3">
          <div className="flex flex-wrap items-center gap-2">
            <span className="font-semibold text-sm">Session <span className="font-mono">{sessCode(cur.id)}</span></span>
            <span className={`text-[11px] px-1.5 py-0.5 rounded ${STATUS[cur.status]?.cls}`}>{STATUS[cur.status]?.label}</span>
            <span className="text-[11px] text-gray-500">{cur.stream} / {cur.store_scope} · stock {cur.stock_runs || '—'} · rounding {cur.rounding || 'old rule'} · run by {cur.created_by} {fmtDT(cur.created_at)}</span>
            {cur.selection?.ran_with_stock_warning && <span className="text-[11px] text-amber-700 inline-flex items-center gap-1"><AlertTriangle size={12} /> run on old stock / empty pool after a warning</span>}
            {cur.selection?.left_out_count > 0 && (
              <button onClick={() => openLeftOut(cur)} className="text-[11px] text-amber-800 underline decoration-dotted underline-offset-2"
                title="Stores with MBQ this run left out by the Store Master: set 0 (inactive), CONS before its days, not in the store master …">
                Left out: {cur.selection.left_out_count} store × stream</button>)}
            <span className="ml-auto flex gap-2">
              {cur.status === 'DRAFT' && canRun && <button onClick={() => act('submit')} disabled={busy} className="btn-primary btn-sm flex items-center gap-1"><Send size={12} /> Submit for approval</button>}
              {cur.status === 'SUBMITTED' && canApprove && <>
                {/* user 2026-12-01: an approver may approve their own session too (admins are told by bell + mail) */}
                <button onClick={() => { setNote(''); setDlg({ kind: 'approve' }) }} disabled={busy}
                  title={mine && !isAdmin ? 'Your own session — you hold Approve session; admins are told when you approve it' : undefined}
                  className="btn-primary btn-sm flex items-center gap-1"><CheckCircle2 size={12} /> Approve</button>
                <button onClick={() => { setNote(''); setDlg({ kind: 'reject' }) }} disabled={busy} className="btn-secondary btn-sm flex items-center gap-1"><XCircle size={12} /> Reject</button>
              </>}
              {OPEN_STATUSES.includes(cur.status) && canRun && <button onClick={() => { setNote(''); setDlg({ kind: 'cancel' }) }} disabled={busy} className="btn-secondary btn-sm flex items-center gap-1"><Ban size={12} /> Cancel</button>}
            </span>
          </div>
          {cur.decision_note && <div className="text-[11px] text-gray-600">Note from {cur.decided_by}: “{cur.decision_note}”</div>}
          <div className="flex flex-wrap gap-2">
            <Kpi label="Ref lines" value={rows.length} />
            <Kpi label="Units allocated" value={<Fig v={totUnits} />} tone="text-green-700" />
            <Kpi label="Total required" value={<Fig v={totReq} />} tone="text-amber-700" />
            <Kpi label="Pending taken off" value={<Fig v={cur.pend_deducted || 0} />} tip="Need already covered by open FA / CONS pending" />
            <Kpi label="Above required" value={over} tone={over ? 'text-amber-700' : 'text-gray-900'} tip="Lines where whole packs send more than the need — click to show them"
              active={tile === 'over'} onClick={over ? () => { setView('lines'); setTile(t => (t === 'over' ? null : 'over')) } : undefined} />
            <Kpi label="Split ≠ line" value={badSplit} tone={badSplit ? 'text-red-600' : 'text-gray-900'} tip="Lines whose actual-article split does not add up — fix before submitting; click to show them"
              active={tile === 'split'} onClick={badSplit ? () => { setView('lines'); setTile(t => (t === 'split' ? null : 'split')) } : undefined} />
            {tile && <button onClick={() => setTile(null)} className="self-center text-[11px] px-2 py-0.5 rounded-full bg-primary-50 text-primary-700 border border-primary-200 inline-flex items-center gap-1">
              Showing: {TILE[tile][0]} <X size={11} /></button>}
          </div>
          <div className="flex items-center gap-1 border-b">
            {[['lines', 'Ref lines (store-wise)'], ['rdc', 'RDC-wise (ref → RDC → articles)']].map(([k, l]) => (
              <button key={k} onClick={() => setView(k)} className={`px-3 py-1.5 text-[12px] border-b-2 -mb-px ${view === k ? 'border-primary-600 text-primary-700 font-semibold' : 'border-transparent text-gray-600'}`}>{l}</button>))}
          </div>
          {view === 'lines'
            ? <GhTable id="lines" prefsPrefix={PREFS} exportPage={PAGE} rows={shownRows} columns={lineCols} rowKey={r => r.id}
              csvName={`facons_alloc_session_${sessionId}`} stickyFirst compact
              totals={shown => ({ priority: 'TOTAL', mbq: shown.reduce((s, r) => s + (+r.mbq || 0), 0), required: shown.reduce((s, r) => s + (+r.required || 0), 0),
                open_pending: shown.reduce((s, r) => s + (+r.open_pending || 0), 0), alloc_qty: shown.reduce((s, r) => s + (+r.alloc_qty || 0), 0),
                article_qty: shown.reduce((s, r) => s + (+r.article_qty || 0), 0) })}
              emptyText={loading ? 'Loading…' : 'No allocated lines in this session'} />
            : <GhTable id="rdc" prefsPrefix={PREFS} exportPage={PAGE} rows={rdcRows} columns={rdcCols} rowKey={r => `${r.stream}|${r.rdc}|${r.ref_art}`}
              csvName={`facons_alloc_session_${sessionId}_rdc`} stickyFirst compact
              totals={shown => ({ stream: 'TOTAL', required: shown.reduce((s, r) => s + (+r.required || 0), 0), alloc_qty: shown.reduce((s, r) => s + (+r.alloc_qty || 0), 0),
                article_qty: shown.reduce((s, r) => s + (+r.article_qty || 0), 0), open_pending: shown.reduce((s, r) => s + (+r.open_pending || 0), 0) })}
              emptyText="No lines" />}
          {!canExport && <div className="text-[10px] text-gray-400">CSV download needs “Export CSV” on Allocation.</div>}
        </div>
      )}

      {leftOut && (
        <Modal title={`Session ${sessCode(leftOut.id)} · left out by the Store Master`} onClose={() => setLeftOut(null)} width={900}>
          <div className="text-gray-600">Stores with MBQ for the stream that this run did not allocate to — change them on FA &amp; CONS › Store Master
            (ACTIVE 1 / 0, the store’s CONS days; CONS goes to a UPC store only from {leftOut.selection?.cons_days_before_open ?? '…'} days before opening).
            {leftOut.selection.left_out_count > (leftOut.selection.left_out || []).length && ` First ${(leftOut.selection.left_out || []).length} shown.`}</div>
          <GhTable id="leftOut" prefsPrefix={PREFS} exportPage={PAGE} displayFrom="sessions" slim maxHeight="55vh" rows={leftOut.selection.left_out || []}
            rowKey={(r, i) => `${r.stream}|${r.st_cd}|${i}`} csvName={`facons_alloc_${leftOut.id}_left_out`} emptyText="None"
            columns={[{ key: 'stream', label: 'STREAM' }, { key: 'st_cd', label: 'STORE', cls: 'font-mono' }, { key: 'st_nm', label: 'STORE NAME' },
              { key: 'status', label: 'STATUS' }, { key: 'op_dt', label: 'OP DATE', value: r => r.op_dt, render: r => fmtDay(r.op_dt) },
              { key: 'code', label: 'REASON', value: r => ({ CONS_LATER: 'CONS later', INACTIVE: 'Set 0 (inactive)', SET_IN: 'Set 0 (inactive)', NO_OPEN_DATE: 'No opening date', NOT_IN_MASTER: 'Not in store master', NO_RDC: 'No RDC', NOT_ADDED: 'Not added' }[r.code] || r.code) },
              { key: 'why', label: 'WHY', wrap: true }, { key: 'mbq_rows', label: 'MBQ ROWS', align: 'right' }]} />
          <div className="flex justify-end"><Link to="/fa-cons/store-list" className="btn-secondary btn-sm">Open Store Master</Link></div>
        </Modal>
      )}

      {stockAsk && (
        <Modal title="Check the stock before this run" onClose={() => setStockAsk(null)}>
          <ul className="list-disc pl-4 space-y-1 text-amber-900">{stockAsk.flatMap(ch => ch.problems).map(p => <li key={p}>{p}</li>)}</ul>
          <StockAgeNotice streams={stockAsk.map(ch => ch.stream)} fresh={fresh} link />
          <div className="text-gray-600">Running anyway uses this stock as it is; the session shows that it was run after this warning.</div>
          <div className="flex justify-end gap-2">
            <Link to="/fa-cons/stock" className="btn-secondary btn-sm">Go to Stock &amp; MSA</Link>
            <button onClick={() => run(true)} disabled={running} className="btn-primary btn-sm">Run anyway</button>
          </div>
        </Modal>
      )}

      {dlg && (
        <Modal title={{ approve: `Approve session ${sessCode(sessionId)}`, reject: `Reject session ${sessCode(sessionId)}`, cancel: `Cancel session ${sessCode(sessionId)}` }[dlg.kind]} busy={busy} onClose={() => setDlg(null)}>
          {dlg.kind === 'approve' && <div>{rows.length} line(s), {num(totUnits)} units move to Pending Allocation as open lines. Refused if any store × ref went into Pending after this run (re-run then).</div>}
          {dlg.kind === 'approve' && mine && !isAdmin && <div className="text-amber-800">This is your own session: you may approve it because you hold Approve session. Every Admin / Super Admin is told (bell + mail).</div>}
          {dlg.kind === 'reject' && <div>The session is closed as Rejected — nothing goes to Pending and it cannot be submitted again. The maker runs the allocation again (on the latest stock) to send.</div>}
          {dlg.kind === 'cancel' && <div>The session stays in the list as Cancelled; nothing goes to Pending.</div>}
          <label className="block"><span className="font-semibold">{dlg.kind === 'approve' ? 'Note (optional)' : 'Reason (required, at least 5 characters)'}</span>
            <textarea className="input mt-1 !text-xs" rows={2} value={note} onChange={e => setNote(e.target.value)} autoFocus /></label>
          <div className="flex justify-end gap-2">
            <button onClick={() => setDlg(null)} className="btn-secondary btn-sm">Back</button>
            <button onClick={() => act(dlg.kind)} disabled={busy || (dlg.kind !== 'approve' && note.trim().length < 5)}
              className={`btn-sm ${dlg.kind === 'approve' ? 'btn-primary' : 'btn-danger'}`}>
              {busy ? 'Working…' : { approve: 'Approve', reject: 'Reject', cancel: 'Cancel session' }[dlg.kind]}
            </button>
          </div>
        </Modal>
      )}

      {artRef && <ArticleModal sessionId={sessionId} refRow={artRef} canEdit={canEdit && OPEN_STATUSES.includes(cur?.status)}
        onClose={() => setArtRef(null)} onSaved={() => { loadResults(sessionId); loadSessions() }} />}
    </div>
  )
}
