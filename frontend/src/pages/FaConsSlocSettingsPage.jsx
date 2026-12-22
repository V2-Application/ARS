import { useEffect, useMemo, useState } from 'react'
import { RefreshCw, Save, Store, Boxes, Database, Info, CheckCircle2, Circle } from 'lucide-react'
import toast from 'react-hot-toast'
import { faConsAPI } from '@/services/api'
import useAuthStore from '@/store/authStore'
import { GhTable } from '@/components/reports/GhTable'
import { FcHeader, Segmented, LoadError, errText } from '@/components/facons/FcUi'
import useUnsavedGuard from '@/components/facons/useUnsavedGuard'

const NO_STATUS = "Needs the 'Active / Inactive' permission on SLOC Settings (Settings → Roles)"

const STREAMS = [
  { key: 'FA', label: 'FA', icon: Store },
  { key: 'CONS', label: 'CONS', icon: Boxes },
]
// Each listing SLOC table IS a bucket. Active SLOCs of that table roll into that bucket.
const SOURCES = [
  { key: 'STORE', label: 'Store SLOCs', table: 'ARS_STORE_SLOC_SETTINGS',
    hint: 'Active → Store stock (from ET_STORE_STOCK) — reduces the requirement.' },
  { key: 'MSA', label: 'MSA / DC SLOCs', table: 'ARS_MSA_SLOC_SETTINGS',
    hint: 'Active → MSA / DC pool (from ET_MSA_STK) — available to ship.' },
]

// one SLOC source (store / warehouse) on the shared GhTable — same table as every FA & CONS screen
// (Table Standard: search, cascading filters, sort, Columns, Display, TOTAL, Export)
function SourceCard({ src, items, dirty, onToggle, onAll, totals, snapDate, canSet }) {
  const [onlyStock, setOnlyStock] = useState(false)
  // negative net stock counts as 0 (a SLOC whose issues exceed receipts has nothing to send)
  const qtyOf = (sloc) => Math.max(0, Number(totals?.[sloc] || 0))
  const totalQty = items.reduce((n, r) => n + qtyOf(r.sloc), 0)
  const pctOf = (qv) => (totalQty > 0 ? (qv / totalQty) * 100 : 0)
  const rows = useMemo(() => items.filter(r => !onlyStock || qtyOf(r.sloc) > 0)
    .map(r => ({ ...r, qty: qtyOf(r.sloc), pct: pctOf(qtyOf(r.sloc)), listing: `${r.listing_status || ''}${r.kpi ? ` · ${r.kpi}` : ''}`, on: r.active ? 'On' : 'Off' })),
  [items, onlyStock, totals])   // eslint-disable-line react-hooks/exhaustive-deps
  const active = items.filter(r => r.active).length
  const withStock = items.filter(r => qtyOf(r.sloc) > 0).length
  const activeQty = items.filter(r => r.active).reduce((n, r) => n + qtyOf(r.sloc), 0)
  const coverPct = pctOf(activeQty)
  const columns = useMemo(() => [
    { key: 'sloc', label: 'SLOC', cls: 'font-mono' },
    { key: 'qty', label: 'STOCK QTY', align: 'right', tip: `Live stock in this SLOC${snapDate ? ` · ${snapDate}` : ''}` },
    { key: 'pct', label: '% SHARE', align: 'right', tip: "Share of this source's total stock", render: r => (r.qty > 0 ? `${r.pct.toFixed(r.pct < 10 ? 1 : 0)}%` : '') },
    { key: 'listing', label: 'LISTING (READ ONLY)' },
    { key: 'on', label: 'ACTIVE', render: r => (
      <button onClick={() => onToggle(r)} disabled={!canSet} title={canSet ? undefined : NO_STATUS}
        className={`inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[10px] font-semibold disabled:cursor-not-allowed ${r.active ? 'bg-emerald-100 text-emerald-700' : 'bg-gray-100 text-gray-400'}`}>
        {r.active ? <CheckCircle2 size={11} /> : <Circle size={11} />}{r.active ? 'On' : 'Off'}
      </button>) },
  ], [canSet, onToggle, snapDate])

  return (
    <div className="card p-3 space-y-2">
      <div className="flex items-center justify-between gap-2 flex-wrap text-sm">
        <div className="flex items-center gap-2 flex-wrap font-semibold">
          <Database size={14} className="text-primary-500" /> {src.label}
          <span className="badge-gray font-mono !text-[9px]">{src.table}</span>
          <span className="badge-primary">{active} active / {items.length}</span>
          <span className="badge-gray !text-[9px]" title="SLOCs that carry stock right now">{withStock} with stock</span>
        </div>
        <div className="flex items-center gap-2 text-[10px]">
          <button onClick={() => setOnlyStock(v => !v)} title="Show only SLOCs that carry stock"
            className={`inline-flex items-center gap-1 px-2 py-0.5 rounded-md font-semibold border ${onlyStock ? 'bg-primary-600 text-white border-primary-600' : 'bg-white text-gray-500 border-gray-300'}`}>
            <Boxes size={12} /> With stock</button>
          {canSet && <>
            <button onClick={() => onAll(src.key, true)} className="font-semibold text-emerald-600 hover:underline">All on</button>
            <button onClick={() => onAll(src.key, false)} className="font-semibold text-gray-500 hover:underline">All off</button>
          </>}
        </div>
      </div>
      <div className="text-[10px] text-gray-500">On covers <b className="text-emerald-700">{Math.round(activeQty).toLocaleString('en-IN')}</b> of {Math.round(totalQty).toLocaleString('en-IN')} ({coverPct.toFixed(coverPct < 10 ? 1 : 0)}%){snapDate ? ` · stock @ ${snapDate}` : ''}</div>
      <GhTable id={`sloc_${src.key}`} prefsPrefix="faConsSloc.table." exportPage="PAGE_FA_SLOC_SETTINGS" rows={rows} columns={columns}
        rowKey={r => `${r.source}:${r.sloc}`} csvName={`facons_sloc_${src.key}`} compact maxHeight="calc(100vh - 360px)" defaultSort={{ key: 'qty', dir: 'desc' }}
        rowClass={r => (dirty.has(`${r.source}:${r.sloc}`) ? 'bg-amber-50' : '')}
        totals={shown => ({ sloc: 'TOTAL', qty: shown.reduce((n, r) => n + r.qty, 0), pct: '' })} emptyText="No SLOCs" />
    </div>
  )
}

const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']
function fmtDate(iso) {
  if (!iso) return null
  const m = String(iso).slice(0, 10).match(/^(\d{4})-(\d{2})-(\d{2})$/)
  return m ? `${m[3]}-${MONTHS[+m[2] - 1]}-${m[1]}` : iso
}

export default function FaConsSlocSettingsPage() {
  const can = useAuthStore(s => s.can)
  const canSet = can('PAGE_FA_SLOC_SETTINGS', 'STATUS')
  const canExport = can('PAGE_FA_SLOC_SETTINGS', 'EXPORT')   // GhTable's Export ▾ shows only with it
  const [stream, setStream] = useState('FA')
  const [items, setItems] = useState([])
  const [dirty, setDirty] = useState(new Set())
  const [loading, setLoading] = useState(false)
  const [totals, setTotals] = useState({})       // { STORE: {sloc: qty}, MSA: {sloc: qty} }
  const [totalDates, setTotalDates] = useState({})
  const [syncing, setSyncing] = useState(false)
  const [totalsErr, setTotalsErr] = useState(null)   // live qty failed: said (STOCK QTY would read 0 everywhere)
  // edits are kept on the page until Save: a stream switch, Sync or leaving the page asks first (2026-12-01)
  const askDiscard = useUnsavedGuard(dirty.size, 'SLOC change')

  const load = async (s = stream) => {
    setLoading(true)
    try {
      const { data } = await faConsAPI.listSloc(s)
      setItems(data.data?.items || [])
      setDirty(new Set())
    } catch (e) {
      toast.error(e.response?.data?.detail || 'Failed to load SLOC settings')
    } finally { setLoading(false) }
  }

  // Returns the # of newly-discovered SLOCs (so the caller can reload the list).
  const loadTotals = async (s = stream, { force } = {}) => {
    try {
      const { data } = await faConsAPI.slocStockTotals(s, { force })
      setTotals(data.data?.totals || {})
      setTotalDates(data.data?.dates || {})
      setTotalsErr(null)
      return Number(data.data?.added ?? 0)
    } catch (e) { setTotals({}); setTotalDates({}); setTotalsErr(errText(e)); return 0 }
  }
  const pickStream = async (s) => { if (s !== stream && await askDiscard()) setStream(s) }

  // On page active / stream change: render the SLOC list fast, then fill live qty from the
  // cached probe (which also discovers new SLOCs). No separate DISTINCT-scan sync on this path.
  useEffect(() => {
    let alive = true
    ;(async () => {
      // list and live qty start together (2026-11-30 speed review: they ran one after the other)
      const listing = alive ? load(stream) : null
      setSyncing(true)
      const added = await loadTotals(stream)
      await listing
      if (!alive) return
      setSyncing(false)
      if (added > 0) { toast(`${added} new SLOC${added > 1 ? 's' : ''} discovered`, { icon: '🔄' }); await load(stream) }
    })()
    return () => { alive = false }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [stream])

  const markDirty = keys => setDirty(prev => { const n = new Set(prev); keys.forEach(k => n.add(k)); return n })
  const onToggle = (row) => {
    setItems(prev => prev.map(r => (r.source === row.source && r.sloc === row.sloc) ? { ...r, active: !r.active } : r))
    markDirty([`${row.source}:${row.sloc}`])
  }
  const onAll = (source, val) => {
    setItems(prev => prev.map(r => r.source === source ? { ...r, active: val } : r))
    markDirty(items.filter(r => r.source === source).map(r => `${r.source}:${r.sloc}`))
  }
  // Manual button = thorough: full DISTINCT-scan discovery + a FORCED qty rebuild (bypass cache).
  const onSync = async () => {
    if (!await askDiscard()) return            // Sync reloads the list
    setSyncing(true)
    try {
      const { data } = await faConsAPI.syncSloc(stream, true)
      toast.success(data.message || 'Synced')
      await load(stream)
      await loadTotals(stream, { force: true })
    } catch (e) { toast.error(e.response?.data?.detail || 'Sync failed') }
    finally { setSyncing(false) }
  }
  const onSave = async () => {
    const changed = items.filter(r => dirty.has(`${r.source}:${r.sloc}`))
      .map(r => ({ source: r.source, sloc: r.sloc, stream, active: !!r.active }))
    if (!changed.length) { toast('Nothing changed'); return }
    try { const { data } = await faConsAPI.bulkSloc(changed); toast.success(data.message || 'Saved'); load(stream) }
    catch (e) { toast.error(e.response?.data?.detail || 'Save failed') }
  }

  return (
    <div className="p-4 space-y-3">
      <FcHeader title="SLOC Settings" scope={false} right={<Segmented big options={STREAMS} value={stream} onChange={pickStream} />}>
        Turn each SLOC on/off per stream. <b>Store</b> table active SLOCs → store stock; <b>MSA/DC</b> table active SLOCs → DC pool. Only DIV = FA/CO. Listing columns are read-only.
      </FcHeader>

      <div className="flex flex-wrap items-center gap-2">
        <button onClick={onSync} disabled={syncing} className="btn-secondary btn-sm flex items-center gap-1.5">
          <RefreshCw size={14} className={syncing || loading ? 'animate-spin' : ''} /> {syncing ? 'Syncing…' : 'Sync from stock'}
        </button>
        <button onClick={onSave} disabled={!canSet} title={canSet ? undefined : NO_STATUS}
          className="btn-primary btn-sm flex items-center gap-1.5">
          <Save size={14} /> Save changes{dirty.size ? ` (${dirty.size})` : ''}
        </button>
        <div className="flex items-start gap-1.5 text-[10.5px] text-gray-500 ml-auto max-w-[520px]">
          <Info size={13} className="text-primary-500 shrink-0 mt-0.5" />
          <span>Active/Inactive is independent per stream. The <b>{stream}</b> tab edits {stream}; switch tabs for the other. Run <b>Stock &amp; MSA</b> after changing this.</span>
        </div>
        {dirty.size > 0 && <span className="text-[11px] text-amber-700 font-semibold">{dirty.size} unsaved — Save before you switch stream or leave</span>}
      </div>
      {totalsErr !== null && <LoadError what="The live stock per SLOC" why={totalsErr ? `${totalsErr} — STOCK QTY shows 0 until it loads` : 'STOCK QTY shows 0 until it loads'}
        onRetry={() => loadTotals(stream)} />}

      <div className="grid grid-cols-1 xl:grid-cols-2 gap-4">
        {SOURCES.map(src => (
          <SourceCard key={src.key} src={src} items={items.filter(r => r.source === src.key)}
            dirty={dirty} onToggle={onToggle} onAll={onAll} canSet={canSet}
            totals={totals[src.key] || {}} snapDate={fmtDate(totalDates[src.key])} />
        ))}
      </div>
      {!canExport && <div className="text-[10px] text-gray-400">CSV download needs “Export CSV” on SLOC Settings.</div>}
    </div>
  )
}
