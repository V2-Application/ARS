/**
 * Size uplift bands per MAJ_CAT — Listing page › Size Uplift › "Per category".
 *
 * Option slot plan, Phase 4. The size uplift lifts a design whose sizes cover only
 * part of the store's size plan (share = CONT of its sizes ÷ the whole plan) to the
 * band's "lift to" share, in the sizes it has, from warehouse pieces nobody else gets.
 * The page bands (default 40→60, 60→80, 80→100) are used for every category; rows
 * here give one category its own bands.
 *
 * Full-screen stacked window (user rule: each next level opens on top, ← back / Esc
 * steps back one window); the change log opens as a second window on top. Tables are
 * the shared GhTable (Table Standard). Remove asks with confirmDialog.
 *
 * access: export-open — both tables are GhTable with exportPage = PAGE_LISTING, which shows
 * Export ▾ only with can('PAGE_LISTING', 'EXPORT').
 */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { ArrowLeft, History, Loader2, Pencil, Save, Trash2, X } from 'lucide-react'
import toast from 'react-hot-toast'
import { listingAPI } from '@/services/api'
import { GhTable } from '@/components/reports/GhTable'
import { confirmDialog } from '@/components/ui/ConfirmDialog'
import { fmtDateTime } from '@/utils/istTime'

const LISTING_PAGE = 'PAGE_LISTING'
const NO_EDIT = 'Needs the Listing › Edit permission (Settings → Roles)'
const DEFAULT_BANDS = '0.4-0.6,0.6-0.8,0.8-1'
const errText = (e) => e?.response?.data?.detail || e?.message || 'Request failed'
const othersOwnEsc = () => document.querySelector('[role="dialog"][aria-modal="true"]')
  || document.querySelector('.fixed.z-\\[66\\]')

// '0.4-0.6,0.6-0.8' / '40-60, 60-80' → [[0.4,0.6],[0.6,0.8]] (same reading as the server)
export function parseBands(txt) {
  const out = []
  for (const part of String(txt || '').replace(/;/g, ',').split(',')) {
    const bits = part.replace(/→|>/g, '-').split('-').map((b) => b.trim().replace(/%$/, '')).filter(Boolean)
    if (bits.length !== 2) continue
    let [f, t] = bits.map(Number)
    if (!Number.isFinite(f) || !Number.isFinite(t)) continue
    if (f > 1) f /= 100
    if (t > 1.0001) t /= 100
    if (f > 0 && f < t && t <= 1 + 1e-9) out.push([+f.toFixed(4), +Math.min(t, 1).toFixed(4)])
  }
  const seen = new Set()
  return out.filter(([f, t]) => (seen.has(`${f}-${t}`) ? false : seen.add(`${f}-${t}`))).sort((a, b) => a[0] - b[0] || a[1] - b[1])
}
const pct = (v) => `${Math.round(Number(v) * 100)}%`
export const bandWords = (bands) => bands.map(([f, t], i) => {
  const next = bands[i + 1]?.[0]
  return `${pct(f)}${next != null ? `–${pct(next - 0.01)}` : '+'} → ${pct(t)}`
}).join(' · ')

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

function LogWindow({ onBack }) {
  const [rows, setRows] = useState(null)
  useEffect(() => {
    listingAPI.sizeUpliftLog({ limit: 2000 })
      .then(({ data }) => setRows(data.data || []))
      .catch((e) => { toast.error(errText(e)); setRows([]) })
  }, [])
  const columns = useMemo(() => [
    { key: 'CHANGED_AT', label: 'WHEN (IST)', render: (r) => fmtDateTime(r.CHANGED_AT, { label: false }) },
    { key: 'MAJ_CAT', label: 'MAJ_CAT', cls: 'font-mono' },
    { key: 'ACTION', label: 'CHANGE' },
    { key: 'OLD_BANDS', label: 'OLD BANDS', cls: 'font-mono' },
    { key: 'NEW_BANDS', label: 'NEW BANDS', cls: 'font-mono' },
    { key: 'REMARKS', label: 'REMARKS' },
    { key: 'CHANGED_BY', label: 'BY' },
  ], [])
  return (
    <StackWindow z={62} title="Size uplift bands — change log" back="Size uplift per category" onBack={onBack}>
      {rows === null
        ? <div className="flex items-center gap-2 text-sm text-gray-500 py-6 justify-center"><Loader2 className="w-4 h-4 animate-spin" /> Loading…</div>
        : <GhTable id="sizeUpliftLog" prefsPrefix="listing.table." exportPage={LISTING_PAGE}
            rows={rows} columns={columns} rowKey={(r) => r.LOG_ID} csvName="size_uplift_band_log" compact
            maxHeight="calc(100vh - 120px)" emptyText="No changes yet" />}
    </StackWindow>
  )
}

export default function SizeUpliftWindow({ onClose, pageBands, canEdit }) {
  const [data, setData] = useState(null)        // { on, types, bands, max_factor, rows, categories }
  const [form, setForm] = useState({ MAJ_CAT: '', BANDS: '', REMARKS: '' })
  const [saving, setSaving] = useState(false)
  const [showLog, setShowLog] = useState(false)
  const busy = useRef(false)

  const load = useCallback(async () => {
    try {
      const { data: d } = await listingAPI.sizeUplift()
      setData(d.data)
    } catch (e) {
      toast.error(errText(e))
      setData({ bands: pageBands || DEFAULT_BANDS, rows: [], categories: [] })
    }
  }, [pageBands])
  useEffect(() => { load() }, [load])

  useEffect(() => {
    const k = (e) => {
      if (e.key !== 'Escape' || busy.current || othersOwnEsc()) return
      if (showLog) setShowLog(false); else onClose()
    }
    window.addEventListener('keydown', k)
    return () => window.removeEventListener('keydown', k)
  }, [showLog, onClose])

  const page = useMemo(() => {
    const b = parseBands(pageBands)
    return b.length ? b : parseBands(data?.bands || DEFAULT_BANDS)
  }, [pageBands, data])
  const rows = useMemo(() => (data?.rows || []).map((r) => ({
    ...r, READS: bandWords(parseBands(r.BANDS)),
  })), [data])
  const owned = useMemo(() => new Set(rows.map((r) => r.MAJ_CAT)), [rows])
  const parsed = useMemo(() => parseBands(form.BANDS), [form.BANDS])
  const bandsOk = parsed.length > 0
  const cat = form.MAJ_CAT.trim()
  const catOk = !!cat && (!(data?.categories || []).length || data.categories.includes(cat))

  const save = async () => {
    if (!canEdit || !catOk || !bandsOk) return
    setSaving(true)
    try {
      const { data: d } = await listingAPI.saveSizeUplift({ MAJ_CAT: cat, BANDS: form.BANDS, REMARKS: form.REMARKS || null })
      const r = d.data || {}
      toast.success(r.action === 'SAME' ? `${cat}: no change` : `${cat}: bands ${r.new}${r.old ? ` (were ${r.old})` : ''}`)
      setForm({ MAJ_CAT: '', BANDS: '', REMARKS: '' })
      await load()
    } catch (e) { toast.error(errText(e)) } finally { setSaving(false) }
  }

  const remove = useCallback(async (r) => {
    busy.current = true
    const ok = await confirmDialog({
      tone: 'danger', title: `Remove ${r.MAJ_CAT}'s own bands?`,
      body: `${r.MAJ_CAT} then uses the page bands (${bandWords(page)}) instead of ${r.READS} from the next run. The change is logged.`,
      confirmLabel: 'Remove',
    })
    busy.current = false
    if (!ok) return
    try {
      await listingAPI.deleteSizeUplift(r.MAJ_CAT)
      toast.success(`${r.MAJ_CAT}: uses the page bands now`)
      await load()
    } catch (e) { toast.error(errText(e)) }
  }, [page, load])

  const columns = useMemo(() => [
    { key: 'MAJ_CAT', label: 'MAJ_CAT', cls: 'font-mono' },
    { key: 'BANDS', label: 'BANDS', cls: 'font-mono', tip: 'from share - lift to, one pair per band row' },
    { key: 'READS', label: 'READS AS', tip: 'share of the store size plan the design has → the share it is lifted to' },
    { key: 'BAND_ROWS', label: 'ROWS', align: 'right' },
    { key: 'REMARKS', label: 'REMARKS' },
    { key: 'UPDATED_BY', label: 'UPDATED BY' },
    { key: 'UPDATED_AT', label: 'UPDATED (IST)', render: (r) => fmtDateTime(r.UPDATED_AT, { label: false }) },
    { key: '_act', label: '', render: (r) => (
      <span className="inline-flex gap-2">
        <button disabled={!canEdit} title={canEdit ? 'Change these bands' : NO_EDIT}
          onClick={() => setForm({ MAJ_CAT: r.MAJ_CAT, BANDS: r.BANDS, REMARKS: r.REMARKS || '' })}
          className="inline-flex items-center gap-0.5 text-indigo-600 hover:underline disabled:text-gray-300 disabled:no-underline">
          <Pencil size={11} /> Edit</button>
        <button disabled={!canEdit} title={canEdit ? 'Use the page bands again' : NO_EDIT}
          onClick={() => remove(r)}
          className="inline-flex items-center gap-0.5 text-red-600 hover:underline disabled:text-gray-300 disabled:no-underline">
          <Trash2 size={11} /> Remove</button>
      </span>) },
  ], [canEdit, remove])

  return (
    <>
      <StackWindow z={60} title="Size uplift bands per category" back="Listing" onBack={onClose}>
        <div className="space-y-3 text-xs">
          <div className="card p-3 space-y-1 text-gray-600 leading-relaxed">
            <div>
              <b>Size uplift</b> lifts a design that has only part of the store's size plan in stock: its sizes
              cover a <b>share</b> of the plan (e.g. 45 %), so it would get only 45 % of a display. The band lifts it to
              the <b>lift to</b> share, in the sizes it has, using warehouse pieces nobody else gets.
            </div>
            <div>
              Page bands <b className="text-indigo-700">{bandWords(page)}</b> are used for every category without its own
              rows below (change them on the Listing page). Below the first band or at 100 %: no change.
            </div>
            <div className="text-gray-500">
              Type the rows as <span className="font-mono">from-lift to</span>, comma separated:
              <span className="font-mono"> 0.4-0.6,0.6-0.8,0.8-1</span> or <span className="font-mono">40-60,60-80,80-100</span>.
            </div>
          </div>

          <div className="card p-3 flex flex-wrap items-end gap-2">
            <label className="flex flex-col gap-0.5">
              <span className="text-[10px] font-semibold text-gray-500">MAJ_CAT</span>
              <input list="su-cats" value={form.MAJ_CAT} disabled={!canEdit}
                onChange={(e) => setForm((f) => ({ ...f, MAJ_CAT: e.target.value.toUpperCase() }))}
                placeholder="type or pick" className="input input-sm w-48 font-mono" />
              <datalist id="su-cats">
                {(data?.categories || []).map((c) => <option key={c} value={c}>{owned.has(c) ? 'has own bands' : ''}</option>)}
              </datalist>
            </label>
            <label className="flex flex-col gap-0.5">
              <span className="text-[10px] font-semibold text-gray-500">BANDS (from-lift to, …)</span>
              <input value={form.BANDS} disabled={!canEdit} placeholder={DEFAULT_BANDS}
                onChange={(e) => setForm((f) => ({ ...f, BANDS: e.target.value }))}
                className="input input-sm w-64 font-mono" />
            </label>
            <label className="flex flex-col gap-0.5 flex-1 min-w-[200px]">
              <span className="text-[10px] font-semibold text-gray-500">REMARKS (optional)</span>
              <input value={form.REMARKS} maxLength={500} disabled={!canEdit}
                onChange={(e) => setForm((f) => ({ ...f, REMARKS: e.target.value }))}
                className="input input-sm w-full" />
            </label>
            <button onClick={save} disabled={!canEdit || !catOk || !bandsOk || saving}
              title={!canEdit ? NO_EDIT : !catOk ? 'Pick a MAJ_CAT from the list' : !bandsOk ? 'At least one row: from < lift to ≤ 1' : undefined}
              className="btn-primary btn-sm flex items-center gap-1.5">
              {saving ? <Loader2 size={13} className="animate-spin" /> : <Save size={13} />}
              {owned.has(cat) ? 'Save change' : 'Add'}
            </button>
            {(form.MAJ_CAT || form.BANDS || form.REMARKS) && (
              <button onClick={() => setForm({ MAJ_CAT: '', BANDS: '', REMARKS: '' })}
                className="btn-secondary btn-sm flex items-center gap-1"><X size={13} /> Clear</button>
            )}
            <button onClick={() => setShowLog(true)} className="btn-secondary btn-sm flex items-center gap-1.5 ml-auto">
              <History size={13} /> Change log
            </button>
          </div>
          {form.BANDS && (bandsOk
            ? <div className="text-[11px] text-indigo-700">Reads as: {bandWords(parsed)}</div>
            : <div className="text-[11px] text-amber-700">No valid row yet — each row is from-lift to, from &lt; lift to ≤ 1.</div>)}
          {cat && !catOk && <div className="text-[11px] text-amber-700">{cat} is not a MAJ_CAT in the store × MAJ_CAT master.</div>}

          {data === null
            ? <div className="flex items-center gap-2 text-sm text-gray-500 py-6 justify-center"><Loader2 className="w-4 h-4 animate-spin" /> Loading…</div>
            : <GhTable id="sizeUpliftCats" prefsPrefix="listing.table." exportPage={LISTING_PAGE}
                rows={rows} columns={columns} rowKey={(r) => r.MAJ_CAT} csvName="size_uplift_per_category" compact
                maxHeight="calc(100vh - 320px)" defaultSort={{ key: 'MAJ_CAT', dir: 'asc' }}
                emptyText={`No category has its own bands — every design uses ${bandWords(page)}`} />}
        </div>
      </StackWindow>
      {showLog && <LogWindow onBack={() => setShowLog(false)} />}
    </>
  )
}
