/**
 * Reports › Size Swap — MSA stock on sizes the size plan does not have.
 *
 *   Sizes without plan  one row per MAJ_CAT × inventory size (product master SZ)
 *                       whose MSA size has stock (FNL_Q > 0) and no Master_CONT_SZ
 *                       row at any store or CO. Allocation gives such a size
 *                       CONT 0, so its stock never ships. Edit mode
 *                       (PAGE_SWAP_SZ_REPORT.EDIT): pick the plan size, save with
 *                       remarks → Master_ALC_INPUT_SWAP_SZ.
 *   Size swap           every swap row: is its plan size in the plan, MSA stock it
 *                       moves; change, delete or add a swap.
 *   Change history      every saved swap change (from → to, who, when, remarks,
 *                       MSA stock on that size at the time).
 * VW_MASTER_PRODUCT reads the swap live, so a saved swap moves the stock onto the
 * plan size from the next MSA run (Grid → Listing → Allocation follow).
 */
import { useState, useEffect, useMemo, useCallback } from 'react'
import { useSearchParams } from 'react-router-dom'
import {
  Ruler, RefreshCw, Loader2, Download, X, Pencil, Save, Lock, History, Table2, Shuffle, Wand2, Plus, Trash2, Info,
} from 'lucide-react'
import toast from 'react-hot-toast'
import { swapSzReportAPI } from '../services/api'
import useAuthStore from '@/store/authStore'
import ScopeNote from '@/components/rls/ScopeNote'
import { GhTable, Kpi, fmt, Fig } from '@/components/reports/GhTable'
import DetailHover from '@/components/reports/DetailHover'

const PAGE = 'PAGE_SWAP_SZ_REPORT'   // its VIEW code; actions in backend access_pages/reports.py
const PREFS = 'sizeSwapReport.table.'   // + table id = where each table's layout is kept (unchanged key)
const TABS = [
  { k: 'noplan', label: 'Sizes without plan', icon: Table2 },
  { k: 'swaps', label: 'Size swap', icon: Shuffle },
  { k: 'history', label: 'Change history', icon: History },
]
const STATE = {
  NO_SWAP: { label: 'Pick a plan size', cls: 'bg-amber-50 text-amber-800 border-amber-300', tone: 'text-amber-700' },
  SWAP_UNPLANNED: { label: 'Swap to unplanned size', cls: 'bg-red-50 text-red-700 border-red-200', tone: 'text-red-600' },
  WAITING_MSA: { label: 'Waiting for MSA run', cls: 'bg-sky-50 text-sky-700 border-sky-200', tone: 'text-sky-700' },
  NO_PLAN: { label: 'No size plan', cls: 'bg-orange-50 text-orange-700 border-orange-200', tone: 'text-orange-600' },
  NO_INV_SIZE: { label: 'No size in master', cls: 'bg-gray-50 text-gray-600 border-gray-200', tone: 'text-gray-600' },
}
const EDITABLE = new Set(['NO_SWAP', 'SWAP_UNPLANNED', 'WAITING_MSA'])
// Size swap tab: a swap row's state (backend SWAP_STATES)
const SWAP_STATE = {
  UNPLANNED: { label: 'Swap to unplanned size', cls: 'bg-red-50 text-red-700 border-red-200', tone: 'text-red-600' },
  INV_PLANNED: { label: 'Own size is planned', cls: 'bg-amber-50 text-amber-800 border-amber-300', tone: 'text-amber-700' },
  OK: { label: 'Swap to a plan size', cls: 'bg-emerald-50 text-emerald-700 border-emerald-200', tone: 'text-emerald-700' },
  NO_PLAN: { label: 'No size plan', cls: 'bg-orange-50 text-orange-700 border-orange-200', tone: 'text-orange-600' },
}
const FIXABLE = new Set(['UNPLANNED', 'INV_PLANNED'])
const DEL = '__DELETE__'
const WHAT = { INSERT: 'Added', UPDATE: 'Changed', DELETE: 'Deleted' }
const up = (v) => (v == null ? '' : String(v).trim().toUpperCase())
const keyOf = (mc, inv) => `${up(mc)}|${up(inv)}`
const shown0 = (v) => (v == null || v === '' ? '(no swap)' : v)
// a suggestion equal to the inventory size means "keep the own size" = delete the swap
const sugValue = (inv, sug) => (sug && up(sug) === up(inv) ? DEL : sug)
const sugText = (inv, sug) => (sug && up(sug) === up(inv) ? '(delete swap)' : sug)

const saveBlob = (res, fallback) => {
  const cd = res.headers?.['content-disposition'] || ''
  const m = /filename=([^;]+)/.exec(cd)
  const url = URL.createObjectURL(res.data)
  const a = document.createElement('a')
  a.href = url; a.download = m ? m[1].replace(/"/g, '') : fallback; a.click()
  URL.revokeObjectURL(url)
}

function StateBadge({ s, title, map = STATE }) {
  const st = map[s] || {}
  return <span title={title} className={`inline-block px-1.5 py-0.5 rounded border text-[11px] ${st.cls || ''}`}>{st.label || s}</span>
}

// hover / click tables: the MAJ_CAT's plan sizes on PLAN SIZE, FNL_Q per RDC on MSA FNL_Q.
// Hover shows head/rows; the click window shows `table` in GhTable with DETAIL_TABLE —
// the settings of the page's own tables (Export right, saved layouts, first column frozen).
const pct = (v) => `${Math.round(v * 1000) / 10}%`
const share = (v) => (v == null ? null : Math.round(v * 1000) / 10)   // 0.153 → 15.3: sorts, filters and exports as a number
const pctCell = (v) => (v == null ? '—' : `${v}%`)
const RIGHT = new Set([1, 2, 3])
const DETAIL_TABLE = { exportPage: PAGE, prefsPrefix: PREFS, stickyFirst: true }
const PLAN_COLS = [
  { key: 'SZ', label: 'PLAN SIZE', render: x => <b>{x.SZ}</b> },
  { key: 'STORES', label: 'STORES', align: 'right', tip: 'Stores planned on the size (Master_CONT_SZ, CONT > 0)' },
  { key: 'CO_SHARE', label: 'CO SHARE %', align: 'right', tip: 'CONT of the CO row', render: x => pctCell(x.CO_SHARE) },
  { key: 'AVG_SHARE', label: 'AVG STORE SHARE %', align: 'right', tip: 'Mean CONT of the stores planned on the size', render: x => pctCell(x.AVG_SHARE) },
  { key: 'NOTE', label: 'NOTE', tip: '= INV_SZ · picked (edit mode) · swap now · suggested' },
]
const planDetail = (r, plan, picked) => {
  const inv = r.INV_SZ ?? '(blank)'
  const csvName = `plan_sizes_${r.MAJ_CAT}_${inv}`
  if (!plan) {
    return {
      title: `${r.MAJ_CAT} — no size plan`, sub: 'No row with CONT > 0 in Master_CONT_SZ for this MAJ_CAT',
      head: ['PLAN SIZE', 'STORES', 'CO SHARE', 'AVG STORE SHARE'], rows: [], right: RIGHT,
      empty: 'No plan sizes — the swap takes any size you type',
      table: { id: 'detail-plan', columns: PLAN_COLS, rows: [], csvName },
    }
  }
  const mark = {}
  const items = plan.map((s, i) => {
    const tags = []
    if (r.INV_SZ && up(r.INV_SZ) === up(s.SZ)) tags.push('= INV_SZ')
    if (picked && up(picked) === up(s.SZ)) { tags.push('picked'); mark[i] = 'bg-amber-50' }
    if (r.SWAP_NOW && up(r.SWAP_NOW) === up(s.SZ)) { tags.push('swap now'); mark[i] = mark[i] || 'bg-sky-50' }
    if (r.SUGGEST && up(r.SUGGEST) === up(s.SZ)) { tags.push('suggested'); mark[i] = mark[i] || 'bg-indigo-50' }
    return { SZ: s.SZ, STORES: s.STORES, CO_SHARE: share(s.CO_CONT), AVG_SHARE: share(s.AVG_CONT), NOTE: tags.join(' · '), _mark: mark[i] }
  })
  return {
    title: `${r.MAJ_CAT} — ${plan.length} plan size${plan.length > 1 ? 's' : ''} for INV_SZ ${inv}`,
    sub: 'Master_CONT_SZ, CONT > 0 · STORES = stores planned on the size · CO SHARE = CO row CONT · AVG STORE SHARE = mean CONT of those stores',
    head: ['PLAN SIZE', 'STORES', 'CO SHARE', 'AVG STORE SHARE', ''], right: RIGHT, mark,
    rows: items.map(x => [<b key="s">{x.SZ}</b>, fmt(x.STORES), pctCell(x.CO_SHARE), pctCell(x.AVG_SHARE),
      <span key="t" className="text-[11px] text-gray-500">{x.NOTE}</span>]),
    table: { id: 'detail-plan', columns: PLAN_COLS, rows: items, rowKey: x => x.SZ, rowClass: x => x._mark || '', csvName },
    foot: [r.SWAP_NOW ? `Swap now: ${inv} → ${r.SWAP_NOW}` : `${inv} has no swap yet`,
      r.SUGGEST ? `suggested ${sugText(r.INV_SZ, r.SUGGEST)} (${r.SUGGEST_WHY})` : ''].filter(Boolean).join(' · '),
  }
}
// a swap row in the shape the two tables above read
const swapAsRow = (s) => ({
  MAJ_CAT: s.MAJ_CAT, INV_SZ: s.SIZE_INV, SWAP_NOW: s.SIZE_PLN, SUGGEST: s.SUGGEST, SUGGEST_WHY: s.SUGGEST_WHY,
  RDC_LIST: s.RDC_LIST, FNL_Q: s.MSA_FNL_Q, ARTICLES: s.MSA_ARTICLES,
})
const RDC_COLS = [
  { key: 'RDC', label: 'RDC', render: x => <b>{x.RDC}</b> },
  { key: 'FNL_Q', label: 'FNL_Q', align: 'right', tip: 'ARS_MSA_TOTAL.FNL_Q at the RDC' },
  { key: 'SHARE', label: 'SHARE %', align: 'right', tip: 'RDC FNL_Q ÷ FNL_Q of every RDC', render: x => pctCell(x.SHARE) },
  { key: 'VAR_ART', label: 'VAR_ART', align: 'right', tip: 'Variant articles with stock at the RDC' },
]
const rdcDetail = (r) => {
  const list = r.RDC_LIST || []
  return {
    title: `${r.MAJ_CAT} · INV_SZ ${r.INV_SZ ?? '(blank)'} — MSA FNL_Q by RDC`,
    sub: 'ARS_MSA_TOTAL.FNL_Q per RDC on the latest MSA run · SHARE = RDC FNL_Q ÷ total',
    head: ['RDC', 'FNL_Q', 'SHARE', 'VAR_ART'],
    rows: list.map(x => [<b key="r">{x.RDC}</b>, fmt(x.FNL_Q), r.FNL_Q ? pct(x.FNL_Q / r.FNL_Q) : '—', fmt(x.VAR_ART)]),
    total: ['Total', fmt(r.FNL_Q), '100%', fmt(r.ARTICLES)],
    right: RIGHT,
    table: {
      id: 'detail-rdc', columns: RDC_COLS, rowKey: x => x.RDC, csvName: `fnl_q_by_rdc_${r.MAJ_CAT}_${r.INV_SZ ?? 'blank'}`,
      rows: list.map(x => ({ RDC: x.RDC, FNL_Q: x.FNL_Q, SHARE: r.FNL_Q ? share(x.FNL_Q / r.FNL_Q) : null, VAR_ART: x.VAR_ART })),
      // VAR_ART total = distinct articles (r.ARTICLES), known only when every RDC is shown
      totals: shown => {
        const q = shown.reduce((a, x) => a + (Number(x.FNL_Q) || 0), 0)
        return { FNL_Q: <Fig v={q} />, SHARE: r.FNL_Q ? pctCell(share(q / r.FNL_Q)) : '—', VAR_ART: shown.length === list.length ? fmt(r.ARTICLES) : '' }
      },
    },
    foot: 'Total VAR_ART counts each article once, also when it sits in more than one RDC (shown only when every RDC is shown)',
  }
}

const SUGGEST_TIP = 'The own size when it is a plan size (= delete the swap); else the nearest plan size of the same kind '
  + '(16-17Y → 15Y), then the plan size nearest the current swap size (XS → S); else what other MAJ_CATs swap it to; '
  + 'else the plan\'s only size (A)'
const lastTip = (h) => (h ? `Changed ${h.n}× · last ${h.at} by ${h.by}: ${shown0(h.frm)} → ${h.to ?? '(deleted)'}${h.remarks ? ` · "${h.remarks}"` : ''}` : '')

// plan size picker: the MAJ_CAT's plan sizes (stores · CO share); free text when it has no plan
function SizePicker({ plan, value, onChange, allowDelete }) {
  if (!plan) {
    return (
      <span className="inline-flex items-center gap-1">
        <input value={value === DEL ? '' : value || ''} onChange={e => onChange(e.target.value)}
          placeholder={value === DEL ? '(delete)' : 'size'}
          className="w-20 border border-gray-300 rounded px-1 py-0.5 text-xs" title="This MAJ_CAT has no size plan — any size is taken" />
        {allowDelete && (
          <button onClick={() => onChange(DEL)} title="Delete this swap"><Trash2 size={11} className={value === DEL ? 'text-red-600' : 'text-gray-400 hover:text-red-600'} /></button>
        )}
      </span>
    )
  }
  return (
    <select value={value || ''} onChange={e => onChange(e.target.value)} onClick={e => e.stopPropagation()}
      className={`border rounded px-1 py-0.5 text-xs ${value === DEL ? 'border-red-300 text-red-700' : 'border-gray-300'}`}>
      <option value="">— pick —</option>
      {plan.map(s => (
        <option key={s.SZ} value={s.SZ}>
          {s.SZ} · {s.STORES} st{s.CO_CONT != null ? ` · CO ${pct(s.CO_CONT)}` : ''}
        </option>
      ))}
      {allowDelete && <option value={DEL}>(delete swap)</option>}
    </select>
  )
}

// ── save dialog: the changes, remarks (required), conflicts / problems ────
function SaveDialog({ list, onClose, onSave, saving, conflicts, errors }) {
  const [remarks, setRemarks] = useState('')
  const qty = list.reduce((s, c) => s + (c.value && c.value !== DEL ? c.qty || 0 : 0), 0)
  return (
    <div className="fixed inset-0 z-[70] bg-black/30 flex items-center justify-center p-4">
      <div className="bg-white rounded-lg shadow-2xl w-full max-w-2xl max-h-[85vh] flex flex-col">
        <div className="flex items-center px-4 py-3 border-b border-gray-100">
          <span className="font-semibold text-gray-800 text-sm">Save {list.length} swap change{list.length > 1 ? 's' : ''} on {new Set(list.map(c => c.maj_cat)).size} MAJ_CAT(s)</span>
          <button onClick={onClose} className="ml-auto"><X size={15} className="text-gray-400" /></button>
        </div>
        <div className="px-4 py-3 overflow-auto text-xs space-y-3">
          {conflicts?.length > 0 && (
            <div className="p-2 rounded border border-red-200 bg-red-50 text-red-700">
              <div className="font-semibold mb-1">Someone else changed these swaps after you loaded the page — nothing was saved. Refresh and redo them.</div>
              {conflicts.map(c => <div key={c.MAJ_CAT + c.SIZE_INV}>{c.MAJ_CAT} · {c.SIZE_INV}: you saw {shown0(c.YOU_SAW)}, now <b>{shown0(c.NOW)}</b></div>)}
            </div>
          )}
          {errors?.length > 0 && (
            <div className="p-2 rounded border border-red-200 bg-red-50 text-red-700">
              <div className="font-semibold mb-1">Not saved — fix these first:</div>
              {errors.map((e, i) => <div key={i}>{e.where}: {e.error}</div>)}
            </div>
          )}
          <table className="w-full">
            <thead className="bg-slate-50 text-gray-600">
              <tr>
                <th className="text-left px-2 py-1">MAJ_CAT</th><th className="text-left px-2 py-1">INV_SZ</th>
                <th className="text-left px-2 py-1">FROM</th><th className="text-left px-2 py-1">TO</th>
                <th className="text-right px-2 py-1">MSA STOCK</th>
              </tr>
            </thead>
            <tbody>
              {list.map(c => (
                <tr key={keyOf(c.maj_cat, c.size_inv)} className="border-b border-gray-100">
                  <td className="px-2 py-0.5 font-medium">{c.maj_cat}</td>
                  <td className="px-2 py-0.5">{c.size_inv}</td>
                  <td className="px-2 py-0.5 text-gray-500">{shown0(c.old)}</td>
                  <td className={`px-2 py-0.5 font-semibold ${c.value === DEL ? 'text-red-600' : 'text-amber-700'}`}>{c.value === DEL ? '(delete swap)' : c.value}</td>
                  <td className="px-2 py-0.5 text-right tabular-nums">{fmt(c.qty || 0)}</td>
                </tr>
              ))}
            </tbody>
          </table>
          <div className="p-2 rounded border border-sky-200 bg-sky-50 text-sky-800">
            Written to <span className="font-mono">Master_ALC_INPUT_SWAP_SZ</span> now. The stock moves onto the plan size
            at the <b>next MSA run</b> ({fmt(qty)} pcs on today's MSA); Grid, Listing and Allocation then use the plan size's share.
            The swap applies to every article of the MAJ_CAT with that inventory size, also stock that arrives later.
          </div>
          <div>
            <label className="font-semibold text-gray-700">Remarks <span className="text-red-500">*</span></label>
            <textarea value={remarks} onChange={e => setRemarks(e.target.value)} rows={3} maxLength={1000} autoFocus
              placeholder="Why is this size swapped? (kept in the history with your name and the time)"
              className="mt-1 w-full border border-gray-300 rounded p-2 focus:outline-none focus:border-indigo-400" />
          </div>
        </div>
        <div className="flex justify-end gap-2 px-4 py-3 border-t border-gray-100">
          <button onClick={onClose} className="px-3 py-1.5 text-xs border border-gray-300 rounded hover:bg-gray-50">Cancel</button>
          <button onClick={() => onSave(remarks)} disabled={saving || remarks.trim().length < 3}
            className="flex items-center gap-1 px-3 py-1.5 text-xs bg-indigo-600 text-white rounded hover:bg-indigo-700 disabled:opacity-50">
            {saving ? <Loader2 size={13} className="animate-spin" /> : <Save size={13} />} Save with remarks
          </button>
        </div>
      </div>
    </div>
  )
}

// pending changes of a tab + the save round trip
function usePending(source, onSaved) {
  const [pending, setPending] = useState({})        // { key: { maj_cat, size_inv, old, value, qty } }
  const [dialog, setDialog] = useState(null)        // { conflicts, errors }
  const [saving, setSaving] = useState(false)
  const set = useCallback((c) => setPending(p => {
    const n = { ...p }
    const k = keyOf(c.maj_cat, c.size_inv)
    // back to what is saved = no change
    if (!c.value || (c.value === DEL && !c.old) || (c.value !== DEL && up(c.value) === up(c.old))) delete n[k]
    else n[k] = c
    return n
  }), [])
  const save = async (remarks) => {
    setSaving(true)
    try {
      const changes = Object.values(pending).map(c => ({
        maj_cat: c.maj_cat, size_inv: c.size_inv, size_pln: c.value === DEL ? null : c.value, old: c.old ?? null, source,
      }))
      const r = await swapSzReportAPI.save({ changes, remarks })
      toast.success(r.data?.message || 'Saved')
      setPending({}); setDialog(null)
      onSaved()
    } catch (e) {
      const d = e?.response?.data || {}
      if (e?.response?.status === 409) setDialog({ conflicts: d.conflicts || [] })
      else if (d.errors) setDialog({ errors: d.errors })
      else toast.error(d.detail || 'Save failed')
    } finally {
      setSaving(false)
    }
  }
  return { pending, set, setPending, dialog, setDialog, saving, save }
}

function EditBar({ acc, editing, setEditing, pend, extra }) {
  const n = Object.keys(pend.pending).length
  if (!acc.edit) {
    return <span className="text-[11px] text-gray-400 flex items-center gap-1" title="Settings → Roles › Reports › Size Swap › Edit"><Lock size={11} /> View only</span>
  }
  if (!editing) {
    return (
      <button onClick={() => setEditing(true)} className="flex items-center gap-1 px-2 py-1 text-xs border border-indigo-300 text-indigo-700 rounded hover:bg-indigo-50">
        <Pencil size={12} /> Edit swaps
      </button>
    )
  }
  return (
    <>
      {extra}
      <span className="text-xs text-amber-700">{n} change{n === 1 ? '' : 's'}</span>
      <button onClick={() => pend.setDialog({})} disabled={!n}
        className="flex items-center gap-1 px-2 py-1 text-xs bg-indigo-600 text-white rounded hover:bg-indigo-700 disabled:opacity-50">
        <Save size={12} /> Save…
      </button>
      <button onClick={() => { pend.setPending({}); setEditing(false) }} className="px-2 py-1 text-xs border border-gray-300 rounded hover:bg-gray-50">
        {n ? 'Discard' : 'Done'}
      </button>
    </>
  )
}

// ── Sizes without plan ────────────────────────────────────────────────────
function NoPlanTab({ data, acc, planOf, state, setState, onSaved }) {
  const [editing, setEditing] = useState(false)
  const pend = usePending('NO_PLAN', () => { setEditing(false); onSaved() })
  const rows = useMemo(() => data.rows.filter(r => !state || r.STATE === state), [data.rows, state])
  const pick = (r, v) => pend.set({ maj_cat: r.MAJ_CAT, size_inv: r.INV_SZ, old: r.SWAP_NOW, value: v, qty: r.FNL_Q })
  const applySuggested = (shownRows) => {
    let n = 0
    shownRows.forEach(r => {
      if (EDITABLE.has(r.STATE) && r.SUGGEST && r.STATE !== 'WAITING_MSA' && !pend.pending[keyOf(r.MAJ_CAT, r.INV_SZ)]) { pick(r, sugValue(r.INV_SZ, r.SUGGEST)); n += 1 }
    })
    toast(n ? `Suggested size set on ${n} row(s) — check them, then Save` : 'No row without a choice has a suggestion')
  }
  const columns = useMemo(() => [
    { key: 'MAJ_CAT', label: 'MAJ_CAT', w: 170 },
    { key: 'INV_SZ', label: 'INV_SZ', tip: 'MASTER_PRODUCT.SZ — the article\'s own size, the swap key (SIZE_INV)', value: r => r.INV_SZ ?? '(blank)' },
    {
      key: 'NEW', label: 'PLAN SIZE', nofilter: true,
      tip: 'The plan size this INV_SZ is swapped to (edit mode: pick one). Hover a cell for the MAJ_CAT\'s plan sizes (Master_CONT_SZ, CONT > 0), click it for the full table.',
      value: r => pend.pending[keyOf(r.MAJ_CAT, r.INV_SZ)]?.value ?? (r.STATE === 'WAITING_MSA' ? r.SWAP_NOW : ''),
      render: r => {
        const p = pend.pending[keyOf(r.MAJ_CAT, r.INV_SZ)]
        const plan = planOf(r.MAJ_CAT)
        if (editing && EDITABLE.has(r.STATE)) {
          return (
            <span className={`inline-flex items-center gap-1 ${p ? 'bg-amber-50 rounded px-0.5' : ''}`}>
              <SizePicker plan={plan} value={p ? p.value : (r.STATE === 'WAITING_MSA' ? r.SWAP_NOW : '')}
                onChange={v => pick(r, v || (r.STATE === 'WAITING_MSA' ? r.SWAP_NOW : ''))} allowDelete={!!r.SWAP_NOW} />
              {r.SUGGEST && !p && r.STATE !== 'WAITING_MSA' && (
                <button onClick={() => pick(r, sugValue(r.INV_SZ, r.SUGGEST))} title={`${r.SUGGEST_WHY} — click to use`}
                  className="text-[11px] text-indigo-600 hover:underline">{sugText(r.INV_SZ, r.SUGGEST)}?</button>
              )}
              <DetailHover detail={planDetail(r, plan, p && p.value !== DEL ? p.value : null)} tableProps={DETAIL_TABLE}>
                <Info size={12} className="text-gray-400 hover:text-indigo-600" />
              </DetailHover>
            </span>
          )
        }
        return (
          <DetailHover detail={planDetail(r, plan)} tableProps={DETAIL_TABLE}>
            {r.STATE === 'WAITING_MSA'
              ? <span className="font-semibold text-sky-700">→ {r.SWAP_NOW}</span>
              : <span className="text-gray-300">—</span>}
            <span className="ml-1 text-[11px] text-gray-500 border-b border-dotted border-gray-400 hover:text-indigo-600">{plan ? `${plan.length} plan size${plan.length > 1 ? 's' : ''}` : 'no plan'}</span>
          </DetailHover>
        )
      },
    },
    { key: 'STATE', label: 'STATE', value: r => STATE[r.STATE]?.label, render: r => <StateBadge s={r.STATE} title={r.STATE_TEXT} /> },
    { key: 'SWAP_NOW', label: 'SWAP NOW', tip: 'SIZE_PLN in Master_ALC_INPUT_SWAP_SZ for this INV_SZ today', value: r => r.SWAP_NOW ?? '' },
    {
      key: 'FNL_Q', label: 'MSA FNL_Q', align: 'right',
      tip: 'Warehouse stock the MSA can allocate on this size, all RDCs (Σ ARS_MSA_TOTAL.FNL_Q). Hover a cell for FNL_Q by RDC, click it for the full table.',
      render: r => <DetailHover detail={rdcDetail(r)} tableProps={DETAIL_TABLE} className="border-b border-dotted border-gray-400 hover:text-indigo-600"><Fig v={r.FNL_Q} /></DetailHover>,
    },
    { key: 'ARTICLES', label: 'VAR_ART', align: 'right', tip: 'Variant articles in the MSA on this size (distinct ARS_MSA_TOTAL.ARTICLE_NUMBER)' },
    { key: 'GEN_ARTS', label: 'GEN ARTS', align: 'right' },
    {
      key: 'SUGGEST', label: 'SUGGESTED', tip: SUGGEST_TIP, value: r => sugText(r.INV_SZ, r.SUGGEST) || '',
      render: r => r.SUGGEST ? <span title={r.SUGGEST_WHY}>{sugText(r.INV_SZ, r.SUGGEST)}</span> : '',
    },
    { key: 'SZ_APPLICABLE', label: 'SZ_APPLICABLE' },
    { key: 'SEG', label: 'SEG' }, { key: 'DIV', label: 'DIV' }, { key: 'SUB_DIV', label: 'SUB_DIV' },
    { key: 'CHANGES', label: 'CHANGED', align: 'right', tip: 'Times the swap of this size was changed on this page', render: r => r.CHANGES ? <span title={lastTip(r._H)} className="text-indigo-700">{r.CHANGES}×</span> : '' },
  ], [editing, pend.pending, planOf])   // eslint-disable-line react-hooks/exhaustive-deps

  return (
    <>
      <GhTable id="noplan" prefsPrefix={PREFS} exportPage={PAGE} rows={rows} columns={columns} stickyFirst
        rowKey={r => keyOf(r.MAJ_CAT, r.INV_SZ) + '|' + r.SZ} csvName="sizes_without_plan"
        rowClass={r => (pend.pending[keyOf(r.MAJ_CAT, r.INV_SZ)] ? 'bg-amber-50/40' : '')}
        emptyText={state ? 'No size in this state' : 'Every MSA size with stock has a plan'}
        toolbar={shownRows => (
          <>
            <select value={state} onChange={e => setState(e.target.value)} className="text-xs border border-gray-300 rounded px-1 py-1">
              <option value="">All states</option>
              {Object.entries(STATE).map(([k, v]) => <option key={k} value={k}>{v.label} ({data.kpis.states[k]?.rows || 0})</option>)}
            </select>
            <EditBar acc={acc} editing={editing} setEditing={setEditing} pend={pend}
              extra={<button onClick={() => applySuggested(shownRows)} title="Set the suggested plan size on every shown row that has no choice yet"
                className="flex items-center gap-1 px-2 py-1 text-xs border border-gray-300 rounded hover:bg-gray-50"><Wand2 size={12} /> Use suggested</button>} />
          </>
        )} />
      {pend.dialog && (
        <SaveDialog list={Object.values(pend.pending)} onClose={() => pend.setDialog(null)} onSave={pend.save}
          saving={pend.saving} conflicts={pend.dialog.conflicts} errors={pend.dialog.errors} />
      )}
    </>
  )
}

// ── Size swap (the whole table) ───────────────────────────────────────────
function SwapsTab({ data, acc, planOf, state, setState, onSaved }) {
  const [editing, setEditing] = useState(false)
  const [stockOnly, setStockOnly] = useState(false)
  const [add, setAdd] = useState({ mc: '', inv: '', pln: '' })
  const pend = usePending('SWAP', () => { setEditing(false); onSaved() })
  const existing = useMemo(() => new Set(data.swaps.map(s => keyOf(s.MAJ_CAT, s.SIZE_INV))), [data.swaps])
  const majcats = useMemo(() => [...new Set([...Object.keys(data.plans), ...data.swaps.map(s => s.MAJ_CAT)])].sort(), [data])
  const added = Object.values(pend.pending).filter(c => !existing.has(keyOf(c.maj_cat, c.size_inv)))
  const rows = useMemo(() => data.swaps.filter(s => (!state || s.STATE === state) && (!stockOnly || s.MSA_FNL_Q > 0)),
    [data.swaps, state, stockOnly])
  const pick = (s, v) => pend.set({ maj_cat: s.MAJ_CAT, size_inv: s.SIZE_INV, old: s.SIZE_PLN, value: v || s.SIZE_PLN, qty: s.MSA_FNL_Q })
  const applySuggested = (shownRows) => {
    let n = 0
    shownRows.forEach(s => {
      if (FIXABLE.has(s.STATE) && s.SUGGEST && !pend.pending[keyOf(s.MAJ_CAT, s.SIZE_INV)]) { pick(s, sugValue(s.SIZE_INV, s.SUGGEST)); n += 1 }
    })
    toast(n ? `Suggested size set on ${n} swap(s) — check them, then Save` : 'No shown swap to fix has a suggestion')
  }
  const addOne = () => {
    const mc = add.mc.trim(), inv = add.inv.trim(), pln = add.pln.trim()
    if (!mc || !inv || !pln) return toast.error('MAJ_CAT, inventory size and plan size are needed')
    if (existing.has(keyOf(mc, inv))) return toast.error(`${mc} · ${inv} already has a swap — change it in the table`)
    const stock = data.rows.filter(r => up(r.MAJ_CAT) === up(mc) && up(r.INV_SZ) === up(inv)).reduce((s, r) => s + r.FNL_Q, 0)
    pend.set({ maj_cat: mc, size_inv: inv, old: null, value: pln, qty: stock })
    setAdd({ mc, inv: '', pln: '' })
  }
  const columns = useMemo(() => [
    { key: 'MAJ_CAT', label: 'MAJ_CAT', w: 170 },
    { key: 'SIZE_INV', label: 'SIZE_INV', tip: 'Inventory size (MASTER_PRODUCT.SZ)' },
    {
      key: 'SIZE_PLN', label: 'SIZE_PLN', nofilter: true,
      tip: 'Plan size the MSA shows instead (edit mode: pick one). Hover a cell for the MAJ_CAT\'s plan sizes (Master_CONT_SZ, CONT > 0), click it for the full table.',
      value: r => { const v = pend.pending[keyOf(r.MAJ_CAT, r.SIZE_INV)]?.value; return v === DEL ? '(delete swap)' : v ?? r.SIZE_PLN },
      render: r => {
        const p = pend.pending[keyOf(r.MAJ_CAT, r.SIZE_INV)]
        const plan = planOf(r.MAJ_CAT)
        if (editing) {
          return (
            <span className={`inline-flex items-center gap-1 ${p ? 'bg-amber-50 rounded px-0.5' : ''}`}>
              <SizePicker plan={plan} value={p ? p.value : r.SIZE_PLN} onChange={v => pick(r, v)} allowDelete />
              {r.SUGGEST && !p && FIXABLE.has(r.STATE) && (
                <button onClick={() => pick(r, sugValue(r.SIZE_INV, r.SUGGEST))} title={`${r.SUGGEST_WHY} — click to use`}
                  className="text-[11px] text-indigo-600 hover:underline">{sugText(r.SIZE_INV, r.SUGGEST)}?</button>
              )}
              <DetailHover detail={planDetail(swapAsRow(r), plan, p && p.value !== DEL ? p.value : null)} tableProps={DETAIL_TABLE}>
                <Info size={12} className="text-gray-400 hover:text-indigo-600" />
              </DetailHover>
            </span>
          )
        }
        return (
          <DetailHover detail={planDetail(swapAsRow(r), plan)} tableProps={DETAIL_TABLE}>
            <span className={`font-semibold ${SWAP_STATE[r.STATE]?.tone || ''}`}>{r.SIZE_PLN}</span>
            <span className="ml-1 text-[11px] text-gray-500 border-b border-dotted border-gray-400 hover:text-indigo-600">{plan ? `${plan.length} plan size${plan.length > 1 ? 's' : ''}` : 'no plan'}</span>
          </DetailHover>
        )
      },
    },
    {
      key: 'STATE', label: 'STATE', value: r => SWAP_STATE[r.STATE]?.label,
      tip: 'Swap to unplanned size = SIZE_PLN not in the plan (CONT 0, never ships) · Own size is planned = SIZE_INV is a plan size, the swap is not needed',
      render: r => <StateBadge s={r.STATE} title={r.STATE_TEXT} map={SWAP_STATE} />,
    },
    {
      key: 'MSA_FNL_Q', label: 'MSA FNL_Q', align: 'right',
      tip: 'MSA stock on articles of this MAJ_CAT with this inventory size. Hover a cell for FNL_Q by RDC, click it for the full table.',
      render: r => (r.MSA_FNL_Q
        ? <DetailHover detail={rdcDetail(swapAsRow(r))} tableProps={DETAIL_TABLE} className="border-b border-dotted border-gray-400 hover:text-indigo-600"><Fig v={r.MSA_FNL_Q} /></DetailHover>
        : <span className="text-gray-300">0</span>),
    },
    { key: 'MSA_ARTICLES', label: 'VAR_ART', align: 'right', tip: 'Variant articles in the MSA with this SIZE_INV' },
    {
      key: 'SUGGEST', label: 'SUGGESTED', tip: SUGGEST_TIP, value: r => sugText(r.SIZE_INV, r.SUGGEST) || '',
      render: r => r.SUGGEST ? <span title={r.SUGGEST_WHY}>{sugText(r.SIZE_INV, r.SUGGEST)}</span> : '',
    },
    { key: 'MSA_SZ', label: 'MSA SIZE', tip: 'Size those articles have in the MSA today' },
    { key: 'SZ_APPLICABLE', label: 'SZ_APPLICABLE' },
    { key: 'SEG', label: 'SEG' }, { key: 'DIV', label: 'DIV' }, { key: 'SUB_DIV', label: 'SUB_DIV' },
    { key: 'UPLOAD_DATETIME', label: 'UPLOAD_DATETIME', tip: 'Set to the save time (IST) when changed on this page' },
    { key: 'CHANGES', label: 'CHANGED', align: 'right', render: r => r.CHANGES ? <span title={lastTip(r._H)} className="text-indigo-700">{r.CHANGES}×</span> : '' },
  ], [editing, pend.pending, planOf])   // eslint-disable-line react-hooks/exhaustive-deps
  const addPlan = planOf(add.mc)

  return (
    <>
      {editing && (
        <div className="bg-white border border-gray-200 rounded-lg px-3 py-2 text-xs flex flex-wrap items-center gap-2">
          <span className="font-semibold text-gray-700 flex items-center gap-1"><Plus size={12} /> Add a swap</span>
          <input list="ssr-majcats" value={add.mc} onChange={e => setAdd({ mc: e.target.value, inv: add.inv, pln: '' })} placeholder="MAJ_CAT"
            className="w-48 border border-gray-300 rounded px-1 py-0.5" />
          <datalist id="ssr-majcats">{majcats.map(m => <option key={m} value={m} />)}</datalist>
          <input value={add.inv} onChange={e => setAdd({ ...add, inv: e.target.value })} placeholder="inventory size" className="w-28 border border-gray-300 rounded px-1 py-0.5" />
          <span className="text-gray-400">→</span>
          <SizePicker plan={addPlan} value={add.pln} onChange={v => setAdd({ ...add, pln: v })} />
          <button onClick={addOne} className="px-2 py-0.5 border border-indigo-300 text-indigo-700 rounded hover:bg-indigo-50">Add</button>
          {added.map(c => (
            <span key={keyOf(c.maj_cat, c.size_inv)} className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded bg-amber-50 border border-amber-200">
              {c.maj_cat} · {c.size_inv} → <b>{c.value}</b>
              <button onClick={() => pend.set({ ...c, value: '' })}><Trash2 size={11} className="text-gray-400 hover:text-red-600" /></button>
            </span>
          ))}
        </div>
      )}
      <GhTable id="swaps" prefsPrefix={PREFS} exportPage={PAGE} rows={rows} columns={columns} stickyFirst
        rowKey={r => keyOf(r.MAJ_CAT, r.SIZE_INV)} csvName="size_swap"
        rowClass={r => (pend.pending[keyOf(r.MAJ_CAT, r.SIZE_INV)] ? 'bg-amber-50/40' : FIXABLE.has(r.STATE) ? 'bg-red-50/30' : '')}
        emptyText={state ? 'No swap in this state' : 'The swap table is empty'}
        toolbar={shownRows => (
          <>
            <select value={state} onChange={e => setState(e.target.value)} className="text-xs border border-gray-300 rounded px-1 py-1">
              <option value="">All swaps ({data.swaps.length})</option>
              {Object.entries(SWAP_STATE).map(([s, v]) => <option key={s} value={s}>{v.label} ({data.kpis.swap_states?.[s]?.rows || 0})</option>)}
            </select>
            <label className="flex items-center gap-1 text-xs text-gray-600" title="Only swaps that move MSA stock today">
              <input type="checkbox" checked={stockOnly} onChange={e => setStockOnly(e.target.checked)} /> With MSA stock
            </label>
            <EditBar acc={acc} editing={editing} setEditing={setEditing} pend={pend}
              extra={<button onClick={() => applySuggested(shownRows)} title="Set the suggested plan size on every shown swap to fix that has no choice yet"
                className="flex items-center gap-1 px-2 py-1 text-xs border border-gray-300 rounded hover:bg-gray-50"><Wand2 size={12} /> Use suggested</button>} />
          </>
        )} />
      {pend.dialog && (
        <SaveDialog list={Object.values(pend.pending)} onClose={() => pend.setDialog(null)} onSave={pend.save}
          saving={pend.saving} conflicts={pend.dialog.conflicts} errors={pend.dialog.errors} />
      )}
    </>
  )
}

// ── Change history ────────────────────────────────────────────────────────
function HistoryTab({ reloadKey, acc }) {
  const [hist, setHist] = useState(null)
  const [loading, setLoading] = useState(false)
  useEffect(() => {
    setLoading(true)
    swapSzReportAPI.history()
      .then(r => setHist(r.data?.data || null))
      .catch(e => toast.error(e?.response?.data?.detail || 'Could not read the history'))
      .finally(() => setLoading(false))
  }, [reloadKey])
  const columns = useMemo(() => [
    { key: 'CHANGED_AT', label: 'CHANGED AT (IST)' },
    { key: 'BY', label: 'BY', value: r => r.CHANGED_BY_NAME || r.CHANGED_BY, tip: 'Login in the tooltip', render: r => <span title={r.CHANGED_BY}>{r.CHANGED_BY_NAME || r.CHANGED_BY}</span> },
    { key: 'MAJ_CAT', label: 'MAJ_CAT' },
    { key: 'SIZE_INV', label: 'SIZE_INV' },
    { key: 'OLD_SIZE_PLN', label: 'FROM', value: r => (r.ACTION === 'INSERT' ? '(no swap)' : r.OLD_SIZE_PLN) },
    { key: 'NEW_SIZE_PLN', label: 'TO', value: r => (r.ACTION === 'DELETE' ? '(deleted)' : r.NEW_SIZE_PLN), render: r => <b>{r.ACTION === 'DELETE' ? '(deleted)' : r.NEW_SIZE_PLN}</b> },
    { key: 'ACTION', label: 'WHAT', value: r => WHAT[r.ACTION] || r.ACTION },
    { key: 'SOURCE', label: 'FROM TAB', value: r => (r.SOURCE === 'SWAP' ? 'Size swap' : 'Sizes without plan') },
    { key: 'MSA_SZ', label: 'MSA SIZE THEN' },
    { key: 'MSA_FNL_Q', label: 'MSA FNL_Q THEN', align: 'right' },
    { key: 'MSA_SEQ', label: 'MSA RUN', align: 'right' },
    { key: 'REMARKS', label: 'REMARKS', wrap: true, w: 280 },
    { key: 'CHANGE_ID', label: 'SAVE' },
  ], [])
  if (!hist) return <div className="flex items-center gap-2 text-sm text-gray-500 py-10 justify-center">{loading ? <><Loader2 size={16} className="animate-spin" /> Reading history…</> : 'No history'}</div>
  return (
    <GhTable id="history" prefsPrefix={PREFS} exportPage={PAGE} rows={hist.items} columns={columns} rowKey={r => r.ID}
      csvName="size_swap_history" emptyText="No swap has been changed on this page yet"
      toolbar={<span className="text-xs text-gray-500">{hist.saves} save(s) by {hist.users.length} user(s)</span>} />
  )
}

export default function SizeSwapReportPage() {
  const [params, setParams] = useSearchParams()
  const tab = TABS.some(t => t.k === params.get('tab')) ? params.get('tab') : 'noplan'
  const state = params.get('state') || ''
  const swapState = params.get('sstate') || ''
  const [data, setData] = useState(null)
  const [loading, setLoading] = useState(false)
  const [exporting, setExporting] = useState(false)
  const [reloadKey, setReloadKey] = useState(0)
  // Settings → Roles › Reports › Size Swap: View / Edit / Export — backend checks the same codes
  const can = useAuthStore(s => s.can)
  const acc = { edit: can(PAGE, 'EDIT'), export: can(PAGE, 'EXPORT') }

  const setQ = useCallback((patch) => {
    setParams(p => {
      const n = new URLSearchParams(p)
      Object.entries(patch).forEach(([k, v]) => (v ? n.set(k, v) : n.delete(k)))
      return n
    }, { replace: true })
  }, [setParams])

  const load = useCallback(async (refresh = false) => {
    setLoading(true)
    try {
      const r = await swapSzReportAPI.report(refresh ? { refresh: true } : {})
      setData(r.data?.data || null)
    } catch (e) {
      toast.error(e?.response?.data?.detail || 'Could not load the report')
    } finally {
      setLoading(false)
    }
  }, [])
  useEffect(() => { load() }, [load])
  const onSaved = useCallback(() => { load(); setReloadKey(x => x + 1) }, [load])

  const plans = useMemo(() => Object.fromEntries(Object.entries(data?.plans || {}).map(([mc, p]) => [up(mc), p])), [data])
  const planOf = useCallback((mc) => plans[up(mc)] || null, [plans])

  const doExport = async () => {
    setExporting(true)
    try {
      saveBlob(await swapSzReportAPI.export(), 'size_swap.xlsx')
    } catch {
      toast.error('Export failed')
    } finally {
      setExporting(false)
    }
  }
  const k = data?.kpis || {}
  const st = (s) => k.states?.[s] || { rows: 0, fnl_q: 0 }
  const dmy = (s) => (s ? `${s.slice(8, 10)}-${s.slice(5, 7)}-${s.slice(0, 4)}` : '')

  return (
    <div className="p-4 space-y-3">
      <div className="flex flex-wrap items-start gap-3">
        <div className="flex items-center gap-2">
          <Ruler size={22} className="text-indigo-600" />
          <div>
            <h1 className="text-lg font-bold text-gray-900">Size Swap <ScopeNote className="ml-1 align-middle" /></h1>
            <p className="text-xs text-gray-500">
              MSA sizes with stock that the size plan (<span className="font-mono">Master_CONT_SZ</span>) does not have — swap each
              to a plan size (<span className="font-mono">Master_ALC_INPUT_SWAP_SZ</span>) so its stock is allocated by the plan.
            </p>
          </div>
        </div>
        <div className="flex-1" />
        {data?.msa && (
          <span className="self-center text-[11px] text-gray-500" title={`Read ${data.read_at} IST · plan cached up to 5 min (Refresh reads it again)`}>
            MSA run #{data.msa.sequence_id} · {dmy(data.msa.date)} · {fmt(data.msa.rows)} rows
          </span>
        )}
        <button onClick={() => { load(true); setReloadKey(x => x + 1) }} disabled={loading}
          className="flex items-center gap-1 px-3 py-1.5 text-xs border border-gray-300 rounded hover:bg-gray-50 disabled:opacity-50">
          {loading ? <Loader2 size={13} className="animate-spin" /> : <RefreshCw size={13} />} Refresh
        </button>
        {acc.export && (
          <button onClick={doExport} disabled={exporting || !data}
            className="flex items-center gap-1 px-3 py-1.5 text-xs bg-indigo-600 text-white rounded hover:bg-indigo-700 disabled:opacity-50">
            {exporting ? <Loader2 size={13} className="animate-spin" /> : <Download size={13} />} Export Excel
          </button>
        )}
      </div>

      {!data && loading && <div className="flex items-center gap-2 text-sm text-gray-500 py-10 justify-center"><Loader2 size={16} className="animate-spin" /> Reading the MSA, the size plan and the swap…</div>}

      {data && (
        <>
          <div className="flex flex-wrap gap-2">
            <Kpi label="Sizes without plan" value={fmt(k.rows)} sub={`${fmt(k.majcats)} MAJ_CATs · ${fmt(k.articles)} VAR_ART`}
              active={tab === 'noplan' && !state} onClick={() => setQ({ tab: 'noplan', state: '' })}
              tip="MSA sizes with FNL_Q > 0 and no Master_CONT_SZ row (CONT > 0) at any store or CO — SZ_APPLICABLE Y (or blank) MAJ_CATs" />
            <Kpi label="MSA stock not allocated" value={fmt(k.fnl_q)} sub="pcs (FNL_Q) on those sizes" tone="text-red-600"
              onClick={() => setQ({ tab: 'noplan', state: '' })} tip="Allocation gives these sizes CONT 0 → SZ_MBQ 0, so this stock never ships" />
            {Object.entries(STATE).map(([s, v]) => (
              <Kpi key={s} label={v.label} value={fmt(st(s).rows)} sub={`${fmt(st(s).fnl_q)} pcs`} tone={v.tone}
                active={tab === 'noplan' && state === s} onClick={() => setQ({ tab: 'noplan', state: s })} tip={data.states[s]} />
            ))}
            <Kpi label="Swaps to an unplanned size" value={fmt(k.swaps_unplanned)} sub={`of ${fmt(k.swaps)} swap rows · ${fmt(k.swaps_unplanned_q)} pcs`}
              tone={k.swaps_unplanned ? 'text-red-600' : 'text-gray-900'} active={tab === 'swaps' && swapState === 'UNPLANNED'}
              onClick={() => setQ({ tab: 'swaps', sstate: 'UNPLANNED' })}
              tip="Swap rows whose SIZE_PLN is not a plan size of their MAJ_CAT: stock on them (now or later) is stuck too" />
          </div>
          <div className="flex items-start gap-1.5 text-[11px] text-gray-500">
            <Info size={12} className="mt-0.5 shrink-0" />
            <span>
              Saving on either tab writes the swap master <span className="font-mono">Master_ALC_INPUT_SWAP_SZ</span> at once, and both tabs show it.
              A saved swap is read by <span className="font-mono">VW_MASTER_PRODUCT</span>, so the stock moves onto the plan size at the
              <b> next MSA run</b> (then Grid → Listing → Allocation use that size's share); until then the row shows "Waiting for MSA run".
              Not shown: {fmt(k.skipped_na?.rows)} unplanned sizes ({fmt(k.skipped_na?.fnl_q)} pcs) in {fmt(k.skipped_na?.majcats)} MAJ_CATs with
              SZ_APPLICABLE = N — those split stock evenly over sizes and need no plan. A full re-upload of the swap table in Data Management replaces
              changes made here (the history keeps them).
            </span>
          </div>

          <div className="flex gap-1 border-b border-gray-200">
            {TABS.map(t => (
              <button key={t.k} onClick={() => setQ({ tab: t.k })}
                className={`flex items-center gap-1 px-3 py-1.5 text-xs border-b-2 -mb-px ${tab === t.k ? 'border-indigo-600 text-indigo-700 font-semibold' : 'border-transparent text-gray-500 hover:text-gray-700'}`}>
                <t.icon size={13} /> {t.label}
                {t.k === 'noplan' && <span className="ml-1 text-[10px] px-1 rounded bg-gray-100">{k.rows}</span>}
                {t.k === 'swaps' && k.swaps_unplanned > 0 && <span className="ml-1 text-[10px] px-1 rounded bg-red-50 text-red-700" title="Swaps to an unplanned size">{k.swaps_unplanned}</span>}
                {t.k === 'history' && k.changes > 0 && <span className="ml-1 text-[10px] px-1 rounded bg-gray-100">{k.changes}</span>}
              </button>
            ))}
          </div>

          {tab === 'noplan' && <NoPlanTab data={data} acc={acc} planOf={planOf} state={state} setState={s => setQ({ state: s })} onSaved={onSaved} />}
          {tab === 'swaps' && <SwapsTab data={data} acc={acc} planOf={planOf} state={swapState} setState={s => setQ({ sstate: s })} onSaved={onSaved} />}
          {tab === 'history' && <HistoryTab reloadKey={reloadKey} acc={acc} />}
        </>
      )}
    </div>
  )
}
