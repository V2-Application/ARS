/**
 * MIX factor per MAJ_CAT — Listing page › Mix-Line Aggregation › "Per category".
 *
 * Option slot plan, Phase 2. The MIX factor says how many more pieces a MIX slot
 * holds than a normal option slot (from Phase 3: MIX slots = MIX pieces ÷ (ACS_D ×
 * MIX factor)). The page value is the default; a row here gives one category its own
 * value. Each run stamps the factor on its MIX lines (MIX_F) and records the values
 * used; no quantity reads it yet.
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
const f2 = (v) => (v == null || v === '' || !Number.isFinite(Number(v)) ? '' : Number(v).toFixed(2))
const errText = (e) => e?.response?.data?.detail || e?.message || 'Request failed'
// a confirm dialog or a table popup is open → its own Esc, not this window's
const othersOwnEsc = () => document.querySelector('[role="dialog"][aria-modal="true"]')
  || document.querySelector('.fixed.z-\\[66\\]')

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
    listingAPI.mixFactorLog({ limit: 2000 })
      .then(({ data }) => setRows(data.data || []))
      .catch((e) => { toast.error(errText(e)); setRows([]) })
  }, [])
  const columns = useMemo(() => [
    { key: 'CHANGED_AT', label: 'WHEN (IST)', render: (r) => fmtDateTime(r.CHANGED_AT, { label: false }) },
    { key: 'MAJ_CAT', label: 'MAJ_CAT', cls: 'font-mono' },
    { key: 'ACTION', label: 'CHANGE' },
    { key: 'OLD_FACTOR', label: 'OLD', align: 'right', render: (r) => f2(r.OLD_FACTOR) },
    { key: 'NEW_FACTOR', label: 'NEW', align: 'right', render: (r) => f2(r.NEW_FACTOR) },
    { key: 'REMARKS', label: 'REMARKS' },
    { key: 'CHANGED_BY', label: 'BY' },
  ], [])
  return (
    <StackWindow z={62} title="MIX factor — change log" back="MIX factor per category" onBack={onBack}>
      {rows === null
        ? <div className="flex items-center gap-2 text-sm text-gray-500 py-6 justify-center"><Loader2 className="w-4 h-4 animate-spin" /> Loading…</div>
        : <GhTable id="mixFactorLog" prefsPrefix="listing.table." exportPage={LISTING_PAGE}
            rows={rows} columns={columns} rowKey={(r) => r.LOG_ID} csvName="mix_factor_log" compact
            maxHeight="calc(100vh - 120px)" emptyText="No changes yet" />}
    </StackWindow>
  )
}

export default function MixFactorWindow({ onClose, pageDefault, canEdit }) {
  const [data, setData] = useState(null)        // { default, min, max, rows, categories }
  const [form, setForm] = useState({ MAJ_CAT: '', MIX_FACTOR: '', REMARKS: '' })
  const [saving, setSaving] = useState(false)
  const [showLog, setShowLog] = useState(false)
  const busy = useRef(false)                      // a confirm is open: Esc is the dialog's

  const load = useCallback(async () => {
    try {
      const { data: d } = await listingAPI.mixFactor()
      setData(d.data)
    } catch (e) {
      toast.error(errText(e))
      setData({ default: pageDefault, min: 0.5, max: 5, rows: [], categories: [] })
    }
  }, [pageDefault])
  useEffect(() => { load() }, [load])

  useEffect(() => {
    const k = (e) => {
      if (e.key !== 'Escape' || busy.current || othersOwnEsc()) return
      if (showLog) setShowLog(false); else onClose()
    }
    window.addEventListener('keydown', k)
    return () => window.removeEventListener('keydown', k)
  }, [showLog, onClose])

  const dflt = Number(pageDefault) || Number(data?.default) || 1.2
  const lo = data?.min ?? 0.5
  const hi = data?.max ?? 5
  const rows = useMemo(() => (data?.rows || []).map((r) => ({
    ...r, VS_PAGE: Number(r.MIX_FACTOR) - dflt,
  })), [data, dflt])
  const owned = useMemo(() => new Set(rows.map((r) => r.MAJ_CAT)), [rows])
  const val = Number(form.MIX_FACTOR)
  const valOk = form.MIX_FACTOR !== '' && Number.isFinite(val) && val >= lo && val <= hi
  const cat = form.MAJ_CAT.trim()
  const catOk = !!cat && (!(data?.categories || []).length || data.categories.includes(cat))

  const save = async () => {
    if (!canEdit || !catOk || !valOk) return
    setSaving(true)
    try {
      const { data: d } = await listingAPI.saveMixFactor({ MAJ_CAT: cat, MIX_FACTOR: val, REMARKS: form.REMARKS || null })
      const r = d.data || {}
      toast.success(r.action === 'SAME' ? `${cat}: no change` : `${cat}: MIX factor ${f2(r.new)}${r.old != null ? ` (was ${f2(r.old)})` : ''}`)
      setForm({ MAJ_CAT: '', MIX_FACTOR: '', REMARKS: '' })
      await load()
    } catch (e) { toast.error(errText(e)) } finally { setSaving(false) }
  }

  const remove = useCallback(async (r) => {
    busy.current = true
    const ok = await confirmDialog({
      tone: 'danger', title: `Remove ${r.MAJ_CAT}'s own MIX factor?`,
      body: `${r.MAJ_CAT} then uses the page MIX factor ${f2(dflt)} instead of ${f2(r.MIX_FACTOR)} from the next run. The change is logged.`,
      confirmLabel: 'Remove',
    })
    busy.current = false
    if (!ok) return
    try {
      await listingAPI.deleteMixFactor(r.MAJ_CAT)
      toast.success(`${r.MAJ_CAT}: uses the page MIX factor now`)
      await load()
    } catch (e) { toast.error(errText(e)) }
  }, [dflt, load])

  const columns = useMemo(() => [
    { key: 'MAJ_CAT', label: 'MAJ_CAT', cls: 'font-mono' },
    { key: 'MIX_FACTOR', label: 'MIX FACTOR', align: 'right', render: (r) => <b>{f2(r.MIX_FACTOR)}</b>,
      tip: 'Pieces a MIX slot holds = ACS_D × this (from the slot step)' },
    { key: 'VS_PAGE', label: 'VS PAGE', align: 'right', tip: 'This value minus the page MIX factor',
      render: (r) => (Math.abs(r.VS_PAGE) < 0.005 ? 'same' : `${r.VS_PAGE > 0 ? '+' : ''}${r.VS_PAGE.toFixed(2)}`) },
    { key: 'REMARKS', label: 'REMARKS' },
    { key: 'UPDATED_BY', label: 'UPDATED BY' },
    { key: 'UPDATED_AT', label: 'UPDATED (IST)', render: (r) => fmtDateTime(r.UPDATED_AT, { label: false }) },
    { key: '_act', label: '', render: (r) => (
      <span className="inline-flex gap-2">
        <button disabled={!canEdit} title={canEdit ? 'Change this value' : NO_EDIT}
          onClick={() => setForm({ MAJ_CAT: r.MAJ_CAT, MIX_FACTOR: f2(r.MIX_FACTOR), REMARKS: r.REMARKS || '' })}
          className="inline-flex items-center gap-0.5 text-indigo-600 hover:underline disabled:text-gray-300 disabled:no-underline">
          <Pencil size={11} /> Edit</button>
        <button disabled={!canEdit} title={canEdit ? 'Use the page MIX factor again' : NO_EDIT}
          onClick={() => remove(r)}
          className="inline-flex items-center gap-0.5 text-red-600 hover:underline disabled:text-gray-300 disabled:no-underline">
          <Trash2 size={11} /> Remove</button>
      </span>) },
  ], [canEdit, remove])

  return (
    <>
      <StackWindow z={60} title="MIX factor per category" back="Listing" onBack={onClose}>
        <div className="space-y-3 text-xs">
          <div className="card p-3 space-y-1 text-gray-600 leading-relaxed">
            <div>
              <b>MIX factor</b> = how many more pieces a MIX slot holds than a normal option slot.
              Page value <b className="text-indigo-700">{f2(dflt)}</b> is used for every category without its own row below
              (change it on the Listing page). Allowed {f2(lo)} to {f2(hi)}.
            </div>
            <div className="text-gray-500">
              Example: 34 MIX pieces, ACS_D 12 → factor 1.0 = 3 MIX slots, 1.2 = 2, 2.0 = 1.
              Each run writes the factor on its MIX lines (column MIX_F) and records it with the run settings.
              Nothing uses it for quantities yet — the slot step (Phase 3) will.
            </div>
          </div>

          <div className="card p-3 flex flex-wrap items-end gap-2">
            <label className="flex flex-col gap-0.5">
              <span className="text-[10px] font-semibold text-gray-500">MAJ_CAT</span>
              <input list="mixf-cats" value={form.MAJ_CAT} disabled={!canEdit}
                onChange={(e) => setForm((f) => ({ ...f, MAJ_CAT: e.target.value.toUpperCase() }))}
                placeholder="type or pick" className="input input-sm w-48 font-mono" />
              <datalist id="mixf-cats">
                {(data?.categories || []).map((c) => <option key={c} value={c}>{owned.has(c) ? 'has own value' : ''}</option>)}
              </datalist>
            </label>
            <label className="flex flex-col gap-0.5">
              <span className="text-[10px] font-semibold text-gray-500">MIX FACTOR</span>
              <input type="number" step={0.1} min={lo} max={hi} value={form.MIX_FACTOR} disabled={!canEdit}
                onChange={(e) => setForm((f) => ({ ...f, MIX_FACTOR: e.target.value }))}
                className="input input-sm w-24 text-right" />
            </label>
            <label className="flex flex-col gap-0.5 flex-1 min-w-[200px]">
              <span className="text-[10px] font-semibold text-gray-500">REMARKS (optional)</span>
              <input value={form.REMARKS} maxLength={500} disabled={!canEdit}
                onChange={(e) => setForm((f) => ({ ...f, REMARKS: e.target.value }))}
                className="input input-sm w-full" />
            </label>
            <button onClick={save} disabled={!canEdit || !catOk || !valOk || saving}
              title={!canEdit ? NO_EDIT : !catOk ? 'Pick a MAJ_CAT from the list' : !valOk ? `A number from ${f2(lo)} to ${f2(hi)}` : undefined}
              className="btn-primary btn-sm flex items-center gap-1.5">
              {saving ? <Loader2 size={13} className="animate-spin" /> : <Save size={13} />}
              {owned.has(cat) ? 'Save change' : 'Add'}
            </button>
            {(form.MAJ_CAT || form.MIX_FACTOR || form.REMARKS) && (
              <button onClick={() => setForm({ MAJ_CAT: '', MIX_FACTOR: '', REMARKS: '' })}
                className="btn-secondary btn-sm flex items-center gap-1"><X size={13} /> Clear</button>
            )}
            <button onClick={() => setShowLog(true)} className="btn-secondary btn-sm flex items-center gap-1.5 ml-auto">
              <History size={13} /> Change log
            </button>
          </div>
          {cat && !catOk && <div className="text-[11px] text-amber-700">{cat} is not a MAJ_CAT in the store × MAJ_CAT master.</div>}

          {data === null
            ? <div className="flex items-center gap-2 text-sm text-gray-500 py-6 justify-center"><Loader2 className="w-4 h-4 animate-spin" /> Loading…</div>
            : <GhTable id="mixFactorCats" prefsPrefix="listing.table." exportPage={LISTING_PAGE}
                rows={rows} columns={columns} rowKey={(r) => r.MAJ_CAT} csvName="mix_factor_per_category" compact
                maxHeight="calc(100vh - 300px)" defaultSort={{ key: 'MAJ_CAT', dir: 'asc' }}
                emptyText={`No category has its own value — every MIX line uses ${f2(dflt)}`} />}
        </div>
      </StackWindow>
      {showLog && <LogWindow onBack={() => setShowLog(false)} />}
    </>
  )
}
