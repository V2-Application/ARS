/**
 * Settings › Approvals — one place for every approval in ARS (backend services/approvals,
 * docs/obsidian/Approver Mechanism.md).
 *
 *   Approval sets   sets A, B, C …: levels 1 … top, each naming employees by mobile (one level
 *                   per person in a set); used-by rows, warnings (inactive, no Approve right)
 *   Module mapping  per module, rows "when → set + engine + from level"; the first matching row
 *                   from the top decides; the last active row is 'Every … · Any change'.
 *                   Test: who would approve a made-up change by a maker
 *   Requests        every module's submitted requests: set, engine, who it waits for; an admin
 *                   re-routes a waiting one to today's settings
 *   History         every edit of a set or a module's rows
 * Access: page APPROVALS — View (ADMIN_APPROVALS); Manage approvals (EDIT). ADMIN / SUPER_ADMIN both.
 * URL: ?tab=sets|mapping|requests|history&module=&set=
 */
// access: export-open — the page's GhTables show CSV only on can(PAGE, 'EXPORT') (exportPage)
import { useCallback, useEffect, useMemo, useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import { GitBranch, Layers, Route, Inbox, History, Plus, Save, Copy, Trash2, ArrowUp, ArrowDown, X, Search, Loader2,
  AlertTriangle, FlaskConical, Pencil, RefreshCw, ExternalLink } from 'lucide-react'
import toast from 'react-hot-toast'
import { confirmDialog } from '@/components/ui/ConfirmDialog'
import { approvalsAPI } from '@/services/api'
import useAuthStore from '@/store/authStore'
import SearchableSelect from '@/components/ui/SearchableSelect'
import { GhTable } from '@/components/reports/GhTable'

const PAGE = 'APPROVALS'
const PREFS = 'approvals.table.'
const TABS = [
  { k: 'sets', label: 'Approval sets', icon: Layers },
  { k: 'mapping', label: 'Module mapping', icon: Route },
  { k: 'requests', label: 'Requests', icon: Inbox },
  { k: 'history', label: 'History', icon: History },
]
const ENGINE_TONE = { ANY_ONE_ABOVE: 'bg-indigo-50 text-indigo-800', STEP_BY_STEP: 'bg-sky-50 text-sky-800',
  ALL_APPROVE: 'bg-violet-50 text-violet-800', NO_APPROVAL: 'bg-gray-100 text-gray-700' }
const STATUS_TONE = { PARKED: 'bg-amber-100 text-amber-800', APPLIED: 'bg-emerald-100 text-emerald-800', SCHEDULED: 'bg-emerald-100 text-emerald-800',
  RETURNED: 'bg-orange-100 text-orange-800', REJECTED: 'bg-rose-100 text-rose-800', WITHDRAWN: 'bg-gray-100 text-gray-600' }
const err = (e, what) => toast.error(e?.response?.data?.detail || what, { duration: 9000 })
const Spin = () => <div className="flex items-center gap-2 text-xs text-gray-500 py-6"><Loader2 size={14} className="animate-spin" /> Reading…</div>

export default function ApprovalsPage() {
  const [params, setParams] = useSearchParams()
  const tab = TABS.some(t => t.k === params.get('tab')) ? params.get('tab') : 'sets'
  const storeCan = useAuthStore(s => s.can)
  const isAdmin = useAuthStore(s => (s.roles || []).some(r => ['ADMIN', 'SUPER_ADMIN'].includes(r)))
  const canEdit = isAdmin || storeCan(PAGE, 'EDIT')             // Manage approvals
  const setQ = useCallback((patch) => setParams(p => {
    const n = new URLSearchParams(p)
    Object.entries(patch).forEach(([k, v]) => (v ? n.set(k, v) : n.delete(k)))
    return n
  }, { replace: true }), [setParams])

  const [meta, setMeta] = useState({ modules: [], engines: [] })
  const [sets, setSets] = useState(null)
  const [staff, setStaff] = useState([])
  const loadSets = useCallback(() => approvalsAPI.sets().then(r => setSets(r.data.data)).catch(e => { err(e, 'Could not read the approval sets'); setSets([]) }), [])
  useEffect(() => {
    approvalsAPI.modules().then(r => setMeta(r.data.data)).catch(e => err(e, 'Could not read the modules'))
    approvalsAPI.employees().then(r => setStaff(r.data.data)).catch(() => {})
    loadSets()
  }, [loadSets])

  return (
    <div className="p-4 space-y-3">
      <div className="flex items-start gap-2">
        <GitBranch size={22} className="text-indigo-600" />
        <div>
          <h1 className="text-lg font-bold text-gray-900">Approvals</h1>
          <p className="text-xs text-gray-500 max-w-4xl">One place for every approval: <b>approval sets</b> (A, B, C … — levels with the employees who approve),
            and per module the <b>rows</b> that say which set approves which change and how (<b>engine</b>). Admin and Super Admin approve anything; the maker never approves their own change.</p>
        </div>
      </div>
      <div className="flex flex-wrap gap-1 border-b-2 border-gray-200">
        {TABS.map(t => {
          const on = t.k === tab
          return (
            <button key={t.k} onClick={() => setQ({ tab: t.k === 'sets' ? '' : t.k })}
              className={`flex items-center gap-1.5 px-3.5 py-1.5 text-xs font-semibold rounded-t border border-b-0 -mb-0.5 ${on ? 'bg-white border-gray-200 border-t-2 border-t-indigo-600 text-indigo-700' : 'bg-gray-50 border-transparent text-gray-500 hover:text-gray-800 hover:bg-gray-100'}`}>
              <t.icon size={13} /> {t.label}
            </button>
          )
        })}
      </div>
      {tab === 'sets' && <SetsTab sets={sets} staff={staff} canEdit={canEdit} selected={Number(params.get('set')) || null}
        onSelect={id => setQ({ set: id ? String(id) : '' })} reload={loadSets} />}
      {tab === 'mapping' && <MappingTab meta={meta} sets={sets || []} staff={staff} canEdit={canEdit}
        module={params.get('module') || meta.modules[0]?.KEY || ''} setModule={m => setQ({ module: m })} />}
      {tab === 'requests' && <RequestsTab canEdit={canEdit} />}
      {tab === 'history' && <HistoryTab />}
    </div>
  )
}

// ── Approval sets ────────────────────────────────────────────────────────────
const nextCode = (sets) => {
  const used = new Set((sets || []).map(s => s.CODE))
  return 'ABCDEFGHIJKLMNOPQRSTUVWXYZ'.split('').find(c => !used.has(c)) || ''
}

function SetsTab({ sets, staff, canEdit, selected, onSelect, reload }) {
  const [form, setForm] = useState(null)
  const [saving, setSaving] = useState(false)
  const cur = (sets || []).find(s => s.SET_ID === selected) || null
  useEffect(() => {                                   // the picked set into the form
    if (cur) setForm({ SET_ID: cur.SET_ID, CODE: cur.CODE, NAME: cur.NAME, NOTE: cur.NOTE || '', ACTIVE: cur.ACTIVE,
      LEVELS: cur.LEVELS.map(l => ({ NAME: l.NAME, MOBILES: [...l.MOBILES] })) })
  }, [cur?.SET_ID, cur?.UPDATED_AT])                  // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {                                   // nothing picked: the first set
    if (!selected && sets?.length && !form) onSelect(sets[0].SET_ID)
  }, [selected, sets])                                // eslint-disable-line react-hooks/exhaustive-deps
  if (!sets) return <Spin />

  const byMobile = Object.fromEntries(staff.map(p => [p.MOBILE, p]))
  const known = Object.fromEntries((cur?.LEVELS || []).flatMap(l => (l.PEOPLE || []).map(p => [p.MOBILE, p])))
  const fresh = () => { onSelect(null); setForm({ SET_ID: null, CODE: nextCode(sets), NAME: '', NOTE: '', ACTIVE: true, LEVELS: [{ NAME: '', MOBILES: [] }] }) }
  const copy = () => { onSelect(null); setForm({ ...form, SET_ID: null, CODE: nextCode(sets), NAME: `${form.NAME} (copy)`, LEVELS: form.LEVELS.map(l => ({ ...l, MOBILES: [...l.MOBILES] })) }) }
  const setLevel = (i, patch) => setForm(f => ({ ...f, LEVELS: f.LEVELS.map((l, j) => (j === i ? { ...l, ...patch } : l)) }))
  const move = (i, d) => setForm(f => {
    const L = [...f.LEVELS]; const j = i + d
    if (j < 0 || j >= L.length) return f
    ;[L[i], L[j]] = [L[j], L[i]]
    return { ...f, LEVELS: L }
  })
  const levelOf = (m) => form.LEVELS.findIndex(l => l.MOBILES.includes(m))
  const save = async () => {
    setSaving(true)
    try {
      const r = await approvalsAPI.saveSet(form)
      if (r.data.data.WARNINGS?.length) toast(r.data.message, { icon: '⚠️', duration: 9000 })
      else toast.success(r.data.message)
      await reload()
      onSelect(r.data.data.SET_ID)
    } catch (e) { err(e, 'Could not save the set') } finally { setSaving(false) }
  }
  const remove = async () => {
    if (!await confirmDialog({ tone: 'danger', title: `Delete set ${form.CODE} (${form.NAME})?`, body: 'It is used by no row.', confirmLabel: 'Delete set' })) return
    try { await approvalsAPI.deleteSet(form.SET_ID); toast.success(`Set ${form.CODE} deleted`); setForm(null); onSelect(null); reload() } catch (e) { err(e, 'Could not delete the set') }
  }

  return (
    <div className="grid gap-3 lg:grid-cols-[230px_minmax(0,1fr)] text-xs">
      <div className="space-y-2">
        {sets.map(s => {
          const people = s.LEVELS.reduce((n, l) => n + l.MOBILES.length, 0)
          const used = (s.USED_BY || []).filter(u => u.ACTIVE).length
          return (
            <button key={s.SET_ID} onClick={() => onSelect(s.SET_ID)}
              className={`w-full text-left rounded border px-2.5 py-2 ${s.SET_ID === selected ? 'border-indigo-400 bg-indigo-50/50' : 'border-gray-200 bg-white hover:bg-gray-50'} ${s.ACTIVE ? '' : 'opacity-60'}`}>
              <div className="font-semibold text-gray-900">{s.CODE} · {s.NAME}</div>
              <div className="text-gray-500">{s.LEVELS.length} level{s.LEVELS.length === 1 ? '' : 's'} · {people} {people === 1 ? 'person' : 'people'} · used by {used} row{used === 1 ? '' : 's'}{s.ACTIVE ? '' : ' · inactive'}</div>
              {(s.WARNINGS || []).length > 0 && <div className="text-amber-700 flex items-center gap-1"><AlertTriangle size={11} /> {s.WARNINGS.length} warning{s.WARNINGS.length === 1 ? '' : 's'}</div>}
            </button>
          )
        })}
        {!sets.length && <div className="text-gray-500">No set yet.</div>}
        {canEdit && <button onClick={fresh} className="w-full flex items-center justify-center gap-1 px-3 py-1.5 rounded border border-gray-300 hover:bg-gray-50"><Plus size={12} /> New set</button>}
      </div>
      {form ? (
        <div className="rounded border border-gray-200 bg-white p-3 space-y-3">
          <div className="flex flex-wrap items-end gap-2">
            <label className="grid gap-0.5 text-gray-600 flex-1 min-w-[200px]">Name
              <input value={form.NAME} disabled={!canEdit} onChange={e => setForm({ ...form, NAME: e.target.value })} placeholder="Category planning" className="border border-gray-300 rounded px-2 py-1" /></label>
            <label className="grid gap-0.5 text-gray-600 w-20">Code
              <input value={form.CODE} disabled={!canEdit} onChange={e => setForm({ ...form, CODE: e.target.value.toUpperCase() })} maxLength={10} className="border border-gray-300 rounded px-2 py-1 font-mono" /></label>
            <label className="flex items-center gap-1.5 text-gray-700 pb-1"><input type="checkbox" checked={form.ACTIVE} disabled={!canEdit} onChange={e => setForm({ ...form, ACTIVE: e.target.checked })} /> Active</label>
          </div>
          <label className="grid gap-0.5 text-gray-600">Note
            <input value={form.NOTE} disabled={!canEdit} onChange={e => setForm({ ...form, NOTE: e.target.value })} placeholder="What this set is for" className="border border-gray-300 rounded px-2 py-1" /></label>
          {form.LEVELS.map((l, i) => (
            <div key={i} className="rounded border border-gray-200 p-2 space-y-1.5">
              <div className="flex items-center gap-2">
                <span className="font-semibold text-gray-700 whitespace-nowrap">Level {i + 1}{i === form.LEVELS.length - 1 && form.LEVELS.length > 1 ? ' · top' : ''}</span>
                <input value={l.NAME} disabled={!canEdit} onChange={e => setLevel(i, { NAME: e.target.value })} placeholder="Category planner" className="flex-1 border border-gray-300 rounded px-2 py-0.5" />
                {canEdit && <>
                  <button onClick={() => move(i, -1)} disabled={i === 0} aria-label="Move up" className="p-1 text-gray-500 disabled:opacity-30"><ArrowUp size={12} /></button>
                  <button onClick={() => move(i, 1)} disabled={i === form.LEVELS.length - 1} aria-label="Move down" className="p-1 text-gray-500 disabled:opacity-30"><ArrowDown size={12} /></button>
                  <button onClick={() => setForm(f => ({ ...f, LEVELS: f.LEVELS.filter((_, j) => j !== i) }))} disabled={form.LEVELS.length === 1} aria-label="Remove level" className="p-1 text-rose-600 disabled:opacity-30"><Trash2 size={12} /></button>
                </>}
              </div>
              <div className="flex flex-wrap gap-1 items-center">
                {l.MOBILES.map(m => {
                  const p = known[m] || byMobile[m]
                  const bad = !p || p.ACTIVE === false
                  return (
                    <span key={m} className={`inline-flex items-center gap-1 px-2 py-0.5 rounded-full border ${bad ? 'border-amber-300 bg-amber-50 text-amber-900' : 'border-gray-200 bg-gray-50 text-gray-800'}`}>
                      {p?.NAME || p?.USERNAME || 'unknown'} <span className="text-gray-500 font-mono">{m}</span>
                      {known[m]?.SCOPE && <span className="text-gray-500">· {known[m].SCOPE}</span>}
                      {bad && <AlertTriangle size={10} />}
                      {canEdit && <button onClick={() => setLevel(i, { MOBILES: l.MOBILES.filter(x => x !== m) })} aria-label={`Remove ${m}`}><X size={10} /></button>}
                    </span>
                  )
                })}
                {canEdit && <AddPerson staff={staff} levelOf={levelOf} onAdd={m => setLevel(i, { MOBILES: [...l.MOBILES, m] })} />}
                {!l.MOBILES.length && <span className="text-rose-700">Nobody yet — add at least one employee.</span>}
              </div>
            </div>
          ))}
          {canEdit && <button onClick={() => setForm(f => ({ ...f, LEVELS: [...f.LEVELS, { NAME: '', MOBILES: [] }] }))} className="flex items-center gap-1 px-2.5 py-1 rounded border border-gray-300 hover:bg-gray-50"><Plus size={12} /> Add level</button>}
          {cur && form.SET_ID === cur.SET_ID && (cur.WARNINGS || []).length > 0 && (
            <div className="rounded bg-amber-50 border border-amber-200 text-amber-900 px-2.5 py-1.5 space-y-0.5">
              {cur.WARNINGS.map(w => <div key={w} className="flex gap-1"><AlertTriangle size={11} className="mt-0.5 shrink-0" /> {w}</div>)}
            </div>
          )}
          {cur && form.SET_ID === cur.SET_ID && (
            <div className="text-gray-600">Used by: {(cur.USED_BY || []).length ? cur.USED_BY.map(u => `${u.MODULE_NAME} row ${u.SORT}${u.ACTIVE ? '' : ' (off)'}`).join(' · ') : 'no row yet'}
              {cur.UPDATED_BY && <span className="text-gray-400"> · changed by {cur.UPDATED_BY} {cur.UPDATED_AT}</span>}</div>
          )}
          {canEdit && (
            <div className="flex flex-wrap gap-1.5">
              <button disabled={saving} onClick={save} className="flex items-center gap-1 px-3 py-1.5 rounded bg-indigo-600 text-white font-semibold hover:bg-indigo-700 disabled:opacity-50">{saving ? <Loader2 size={12} className="animate-spin" /> : <Save size={12} />} Save</button>
              {form.SET_ID && <button onClick={copy} className="flex items-center gap-1 px-3 py-1.5 rounded border border-gray-300 hover:bg-gray-50"><Copy size={12} /> Copy set</button>}
              {form.SET_ID && !(cur?.USED_BY || []).length && <button onClick={remove} className="flex items-center gap-1 px-3 py-1.5 rounded border border-gray-300 text-rose-700 hover:bg-rose-50"><Trash2 size={12} /> Delete</button>}
              {!form.SET_ID && <button onClick={() => { setForm(null); if (sets.length) onSelect(sets[0].SET_ID) }} className="px-3 py-1.5 rounded border border-gray-300 hover:bg-gray-50">Cancel</button>}
            </div>
          )}
        </div>
      ) : <div className="text-gray-500">{canEdit ? 'Pick a set, or make a new one.' : 'Pick a set.'}</div>}
    </div>
  )
}

/* add an employee to a level: search by name, mobile or user name; one level per person in a set */
function AddPerson({ staff, levelOf, onAdd }) {
  const [q, setQ] = useState('')
  const [open, setOpen] = useState(false)
  const k = q.trim().toLowerCase()
  const shown = k ? staff.filter(p => `${p.NAME} ${p.MOBILE} ${p.USERNAME}`.toLowerCase().includes(k)).slice(0, 8) : []
  return (
    <span className="relative inline-block">
      <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full border border-dashed border-gray-300 text-gray-500">
        <Search size={10} />
        <input value={q} onFocus={() => setOpen(true)} onBlur={() => setTimeout(() => setOpen(false), 150)}
          onChange={e => { setQ(e.target.value); setOpen(true) }} placeholder="Add by name or mobile" aria-label="Add an employee"
          className="w-40 bg-transparent outline-none" />
      </span>
      {open && shown.length > 0 && (
        <div className="absolute z-20 mt-1 w-80 max-h-60 overflow-auto rounded border border-gray-200 bg-white shadow-lg">
          {shown.map(p => {
            const at = levelOf(p.MOBILE)
            return (
              <button key={p.MOBILE} disabled={at >= 0} onMouseDown={e => e.preventDefault()} onClick={() => { onAdd(p.MOBILE); setQ('') }}
                className="w-full text-left px-2 py-1 hover:bg-indigo-50 disabled:opacity-40 flex flex-wrap gap-1.5">
                <span className="font-semibold text-gray-800">{p.NAME || p.USERNAME}</span>
                <span className="font-mono text-gray-600">{p.MOBILE}</span>
                <span className="text-gray-400">{p.USERNAME}{p.ACTIVE ? '' : ' · inactive'}</span>
                {at >= 0 && <span className="ml-auto text-gray-500">in level {at + 1}</span>}
              </button>
            )
          })}
        </div>
      )}
    </span>
  )
}

// ── Module mapping ───────────────────────────────────────────────────────────
const BLANK_ROW = { SCOPE: '*', WHEN_RULE: 'ALWAYS', THRESHOLD: null, SET_ID: null, ENGINE: 'ANY_ONE_ABOVE', FROM_LEVEL: 1, ACTIVE: true }

function MappingTab({ meta, sets, staff, canEdit, module, setModule }) {
  const mod = meta.modules.find(m => m.KEY === module)
  const [rows, setRows] = useState(null)
  const [edit, setEdit] = useState(null)
  const [saving, setSaving] = useState(false)
  const load = useCallback(() => {
    if (!module) return
    setRows(null)
    approvalsAPI.flows(module).then(r => setRows(r.data.data)).catch(e => { err(e, 'Could not read the rows'); setRows([]) })
  }, [module])
  useEffect(() => { load(); setEdit(null) }, [load])
  const setsById = Object.fromEntries(sets.map(s => [s.SET_ID, s]))
  const conds = Object.fromEntries((mod?.CONDITIONS || []).map(c => [c.KEY, c]))
  const save = async () => {
    setSaving(true)
    try {
      const r = await approvalsAPI.saveFlows(module, edit.map(x => ({ ...x, THRESHOLD: x.THRESHOLD === '' || x.THRESHOLD == null ? null : Number(x.THRESHOLD),
        SET_ID: x.ENGINE === 'NO_APPROVAL' ? null : x.SET_ID, FROM_LEVEL: Number(x.FROM_LEVEL) || 1 })))
      setRows(r.data.data); setEdit(null); toast.success(r.data.message)
    } catch (e) { err(e, 'Could not save the rows') } finally { setSaving(false) }
  }
  const setRow = (i, patch) => setEdit(rs => rs.map((x, j) => (j === i ? { ...x, ...patch } : x)))
  const move = (i, d) => setEdit(rs => { const L = [...rs]; const j = i + d; if (j < 0 || j >= L.length) return rs; [L[i], L[j]] = [L[j], L[i]]; return L })
  const cols = [
    { key: 'SORT', label: 'ROW', align: 'right' },
    { key: 'WHEN_TEXT', label: 'WHEN', render: r => <b>{r.WHEN_TEXT}</b> },
    { key: 'SET_CODE', label: 'SET', value: r => (r.SET_CODE ? `${r.SET_CODE} · ${r.SET_NAME}` : ''), render: r => (r.SET_CODE ? <span><b>{r.SET_CODE}</b> · {r.SET_NAME}</span> : <span className="text-gray-400">—</span>) },
    { key: 'ENGINE_NAME', label: 'ENGINE', render: r => <span className={`px-1.5 rounded ${ENGINE_TONE[r.ENGINE] || ''}`}>{r.ENGINE_NAME}</span> },
    { key: 'FROM_LEVEL', label: 'FROM LEVEL', align: 'right', value: r => (r.SET_CODE ? r.FROM_LEVEL : '') },
    { key: 'ACTIVE', label: 'ON', value: r => (r.ACTIVE ? 'On' : 'Off'), render: r => (r.ACTIVE ? <span className="text-emerald-700 font-semibold">On</span> : <span className="text-gray-400">Off</span>) },
    { key: 'UPDATED_BY', label: 'CHANGED BY', value: r => `${r.UPDATED_BY || ''} ${r.UPDATED_AT || ''}` },
  ]
  return (
    <div className="space-y-3 text-xs">
      <div className="flex flex-wrap items-center gap-2">
        <span className="text-gray-600">Module</span>
        <select value={module} onChange={e => setModule(e.target.value)} className="border border-gray-300 rounded px-2 py-1">
          {meta.modules.map(m => <option key={m.KEY} value={m.KEY}>{m.NAME}</option>)}
        </select>
        {mod?.LINK && <a href={mod.LINK} className="text-indigo-700 hover:underline flex items-center gap-1"><ExternalLink size={11} /> open {mod.NAME}</a>}
        <span className="text-gray-500">The first row from the top whose {mod?.SCOPE_LABEL?.toLowerCase() || 'scope'} and condition fit the change decides. The last active row must be "{mod?.SCOPE_ANY || 'Every'} · Any change".</span>
        <div className="flex-1" />
        {canEdit && !edit && rows && <button onClick={() => setEdit(rows.length ? rows.map(r => ({ SCOPE: r.SCOPE, WHEN_RULE: r.WHEN_RULE, THRESHOLD: r.THRESHOLD, SET_ID: r.SET_ID, ENGINE: r.ENGINE, FROM_LEVEL: r.FROM_LEVEL, ACTIVE: r.ACTIVE })) : [{ ...BLANK_ROW, SET_ID: sets[0]?.SET_ID || null }])}
          className="flex items-center gap-1 px-3 py-1.5 rounded border border-indigo-300 text-indigo-700 font-semibold hover:bg-indigo-50"><Pencil size={12} /> Edit rows</button>}
      </div>
      {mod?.OFF_WITHOUT_ROWS && rows && !edit && (
        rows.some(r => r.ACTIVE)
          ? <div className="rounded border border-indigo-100 bg-indigo-50 px-2 py-1 text-indigo-900">Approval is <b>on</b> for {mod.NAME}: users who are not admins send their rows for approval. With no active row it is off again (saved at once, as before).</div>
          : <div className="rounded border border-amber-200 bg-amber-50 px-2 py-1 text-amber-900">No active row: approval is <b>off</b> for {mod.NAME} — it saves at once, as before. Adding a row switches approval on (admins still save at once).</div>
      )}
      {edit ? (
        <div className="rounded border border-indigo-200 bg-white p-2 space-y-1.5 overflow-x-auto">
          <div className="grid grid-cols-[28px_130px_190px_80px_190px_140px_70px_44px_80px] gap-1.5 text-gray-500 font-semibold min-w-[980px]">
            <span>#</span><span>{mod?.SCOPE_LABEL}</span><span>When</span><span>Number</span><span>Set</span><span>Engine</span><span>From level</span><span>On</span><span />
          </div>
          {edit.map((x, i) => {
            const c = conds[x.WHEN_RULE] || {}
            const s = setsById[x.SET_ID]
            const none = x.ENGINE === 'NO_APPROVAL'
            return (
              <div key={i} className="grid grid-cols-[28px_130px_190px_80px_190px_140px_70px_44px_80px] gap-1.5 items-center min-w-[980px]">
                <span className="text-gray-500 text-right pr-1">{i + 1}</span>
                <select value={x.SCOPE} onChange={e => setRow(i, { SCOPE: e.target.value })} className="border border-gray-300 rounded px-1 py-0.5">
                  <option value="*">{mod?.SCOPE_ANY}</option>{(mod?.SCOPES || []).map(v => <option key={v} value={v}>{mod?.SCOPE_TEXT?.[v] || v}</option>)}
                </select>
                <select value={x.WHEN_RULE} onChange={e => setRow(i, { WHEN_RULE: e.target.value, THRESHOLD: conds[e.target.value]?.THRESHOLD ? x.THRESHOLD : null })} className="border border-gray-300 rounded px-1 py-0.5">
                  {(mod?.CONDITIONS || []).map(cn => <option key={cn.KEY} value={cn.KEY}>{cn.LABEL}</option>)}
                </select>
                {c.THRESHOLD ? <input type="number" min="0" value={x.THRESHOLD ?? ''} onChange={e => setRow(i, { THRESHOLD: e.target.value })} placeholder={c.THRESHOLD} className="border border-gray-300 rounded px-1 py-0.5" /> : <span />}
                <select value={none ? '' : (x.SET_ID || '')} disabled={none} onChange={e => setRow(i, { SET_ID: Number(e.target.value) || null, FROM_LEVEL: 1 })} className="border border-gray-300 rounded px-1 py-0.5 disabled:bg-gray-50">
                  <option value="">{none ? '—' : 'Pick a set'}</option>
                  {sets.filter(st => st.ACTIVE || st.SET_ID === x.SET_ID).map(st => <option key={st.SET_ID} value={st.SET_ID}>{st.CODE} · {st.NAME}</option>)}
                </select>
                <select value={x.ENGINE} onChange={e => setRow(i, { ENGINE: e.target.value })} className="border border-gray-300 rounded px-1 py-0.5" title={(meta.engines.find(en => en.KEY === x.ENGINE) || {}).HELP}>
                  {(meta.engines || []).map(en => <option key={en.KEY} value={en.KEY}>{en.NAME}</option>)}
                </select>
                <select value={x.FROM_LEVEL} disabled={none || !s} onChange={e => setRow(i, { FROM_LEVEL: Number(e.target.value) })} className="border border-gray-300 rounded px-1 py-0.5 disabled:bg-gray-50">
                  {(s ? s.LEVELS : [{ LEVEL: 1 }]).map(l => <option key={l.LEVEL} value={l.LEVEL}>L{l.LEVEL}</option>)}
                </select>
                <input type="checkbox" checked={x.ACTIVE} onChange={e => setRow(i, { ACTIVE: e.target.checked })} aria-label="Row on" />
                <span className="flex gap-0.5">
                  <button onClick={() => move(i, -1)} disabled={i === 0} aria-label="Move up" className="p-1 text-gray-500 disabled:opacity-30"><ArrowUp size={12} /></button>
                  <button onClick={() => move(i, 1)} disabled={i === edit.length - 1} aria-label="Move down" className="p-1 text-gray-500 disabled:opacity-30"><ArrowDown size={12} /></button>
                  <button onClick={() => setEdit(rs => rs.filter((_, j) => j !== i))} aria-label="Remove row" className="p-1 text-rose-600"><Trash2 size={12} /></button>
                </span>
              </div>
            )
          })}
          <div className="flex flex-wrap gap-1.5 pt-1">
            <button onClick={() => setEdit(rs => [...rs, { ...BLANK_ROW, SET_ID: sets[0]?.SET_ID || null }])} className="flex items-center gap-1 px-2.5 py-1 rounded border border-gray-300 hover:bg-gray-50"><Plus size={12} /> Add row</button>
            <div className="flex-1" />
            <button disabled={saving} onClick={save} className="flex items-center gap-1 px-3 py-1.5 rounded bg-indigo-600 text-white font-semibold hover:bg-indigo-700 disabled:opacity-50">{saving ? <Loader2 size={12} className="animate-spin" /> : <Save size={12} />} Save rows</button>
            <button onClick={() => setEdit(null)} className="px-3 py-1.5 rounded border border-gray-300 hover:bg-gray-50">Cancel</button>
          </div>
          <div className="text-gray-500">{(meta.engines || []).map(en => <div key={en.KEY}><b>{en.NAME}</b>: {en.HELP}</div>)}</div>
        </div>
      ) : !rows ? <Spin /> : (
        <GhTable id={`rows.${module}`} prefsPrefix={PREFS} exportPage={PAGE} compact rows={rows} columns={cols} rowKey={r => r.FLOW_ID}
          maxHeight="40vh" csvName={`approval_rows_${module}`} rowClass={r => (r.ACTIVE ? '' : 'opacity-60')}
          emptyText={`Nothing set up — ${mod?.NAME || 'this module'}'s changes cannot be submitted until a row says who approves.`} />
      )}
      {mod && <TestPanel key={mod.KEY} mod={mod} staff={staff} />}
    </div>
  )
}

/* who would approve a made-up change of this module by this maker (data scope not judged) */
function TestPanel({ mod, staff }) {
  // the facts a module's conditions read (CONT% Plan: CO plan, stores, move; Grid Hierarchy: Continue, MAJ_CATs)
  const facts = useMemo(() => (mod.CONDITIONS || []).filter(c => c.FACT), [mod])
  const [f, setF] = useState({ maker_mobile: '', SCOPE: '' })
  const [out, setOut] = useState(null)
  const [busy, setBusy] = useState(false)
  const people = useMemo(() => staff.filter(p => p.ACTIVE).map(p => ({ value: p.MOBILE, label: `${p.NAME || p.USERNAME} · ${p.MOBILE}` })), [staff])
  const run = async () => {
    if (!f.maker_mobile) { setOut({ ERROR: 'Pick the maker first.' }); return }
    setBusy(true)
    const body = { module: mod.KEY, maker_mobile: f.maker_mobile, SCOPE: f.SCOPE }
    facts.forEach(c => { body[c.FACT] = c.KIND === 'bool' ? !!f[c.FACT] : (Number(f[c.FACT]) || (c.FACT === 'MOVE' ? 0 : 1)) })
    try { setOut((await approvalsAPI.test(body)).data.data) } catch (e) { err(e, 'Could not test') } finally { setBusy(false) }
  }
  return (
    <div className="rounded border border-gray-200 bg-slate-50 p-3 space-y-2 max-w-4xl">
      <div className="font-semibold text-gray-800 flex items-center gap-1"><FlaskConical size={13} /> Test a change — who would approve it?</div>
      <div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-5 items-end">
        <label className="grid gap-0.5 text-gray-600 lg:col-span-2">Maker
          <SearchableSelect value={f.maker_mobile} onChange={v => setF({ ...f, maker_mobile: v })} options={people} placeholder="Pick an employee" /></label>
        <label className="grid gap-0.5 text-gray-600">{mod.SCOPE_LABEL}
          <select value={f.SCOPE} onChange={e => setF({ ...f, SCOPE: e.target.value })} className="border border-gray-300 rounded px-1.5 py-1 bg-white">
            <option value="">—</option>{(mod.SCOPES || []).map(v => <option key={v} value={v}>{mod.SCOPE_TEXT?.[v] || v}</option>)}
          </select></label>
        {facts.map(c => (c.KIND === 'bool'
          ? <label key={c.FACT} className="flex items-center gap-1.5 text-gray-700"><input type="checkbox" checked={!!f[c.FACT]} onChange={e => setF({ ...f, [c.FACT]: e.target.checked })} /> {c.TEST}</label>
          : <label key={c.FACT} className="grid gap-0.5 text-gray-600">{c.TEST}<input type="number" min="0" value={f[c.FACT] ?? (c.FACT === 'MOVE' ? 0 : 1)} onChange={e => setF({ ...f, [c.FACT]: e.target.value })} className="border border-gray-300 rounded px-1.5 py-1" /></label>))}
        <button disabled={busy} onClick={run} className="flex items-center justify-center gap-1 px-3 py-1.5 rounded bg-indigo-600 text-white font-semibold hover:bg-indigo-700 disabled:opacity-50">{busy ? <Loader2 size={12} className="animate-spin" /> : <FlaskConical size={12} />} Test</button>
      </div>
      {out && (out.ERROR ? <div className="text-rose-700">{out.ERROR}</div> : (
        <div className="rounded border border-gray-200 bg-white px-3 py-2 space-y-1">
          {out.RULE && <div><b>Row {out.ROW}</b> — {out.RULE} → {out.SET ? <>set <b>{out.SET}</b> · </> : ''}<b>{out.ENGINE}</b></div>}
          {out.DIRECT ? <div className="text-emerald-800">{out.DIRECT}</div> : <div>Waiting for {out.WAITING}</div>}
          {(out.WHY || []).length > 1 && <div className="text-gray-500">{out.WHY.slice(1).join('; ')}</div>}
          {(out.APPROVERS || []).length > 0 && (
            <table className="text-[11px] border border-gray-200">
              <thead className="bg-gray-50 text-gray-600"><tr><th className="px-2 py-0.5 text-left">LEVEL</th><th className="px-2 py-0.5 text-left">APPROVER</th></tr></thead>
              <tbody>{out.APPROVERS.map(a => <tr key={`${a.LEVEL}-${a.LABEL}`} className="border-t border-gray-100"><td className="px-2 py-0.5">L{a.LEVEL} {a.LEVEL_NAME}</td><td className="px-2 py-0.5">{a.LABEL}</td></tr>)}</tbody>
            </table>
          )}
          <div className="text-gray-400">Data scope is checked when a real change is submitted: someone whose scope holds only part approves that part.</div>
        </div>
      ))}
    </div>
  )
}

// ── Requests ─────────────────────────────────────────────────────────────────
function RequestsTab({ canEdit }) {
  const [rows, setRows] = useState(null)
  const [busy, setBusy] = useState(null)
  const load = useCallback(() => { setRows(null); approvalsAPI.requests().then(r => setRows(r.data.data)).catch(e => { err(e, 'Could not read the requests'); setRows([]) }) }, [])
  useEffect(() => { load() }, [load])
  const reroute = async (r) => {
    if (!await confirmDialog({ tone: 'warn', title: `Send ${r.REF_TEXT} to today's approval settings?`, body: 'Its approvals so far start again and the new approvers get a mail.', confirmLabel: 'Send again' })) return
    setBusy(r.REF)
    try { const x = await approvalsAPI.reroute(r.MODULE, r.REF); toast.success(x.data.message, { duration: 8000 }); load() } catch (e) { err(e, 'Could not re-route') } finally { setBusy(null) }
  }
  const cols = [
    { key: 'MODULE_NAME', label: 'MODULE' },
    { key: 'REF_TEXT', label: 'REQUEST', render: r => <a href={r.LINK} className="text-indigo-700 hover:underline">{r.REF_TEXT}</a> },
    { key: 'TITLE', label: 'WHAT', w: 220 },
    { key: 'MAKER', label: 'MADE BY' },
    { key: 'STATUS', label: 'STATUS', render: r => <span className={`px-1.5 rounded text-[11px] font-semibold ${STATUS_TONE[r.STATUS] || 'bg-gray-100'}`}>{r.STATUS}</span> },
    { key: 'SET', label: 'SET' },
    { key: 'ENGINE', label: 'ENGINE' },
    { key: 'WAITING_FOR', label: 'WAITING FOR', w: 320 },
    { key: 'SUBMITTED_AT', label: 'SUBMITTED' },
    { key: 'UPDATED_AT', label: 'LAST CHANGE' },
    ...(canEdit ? [{ key: 'ACT', label: '', value: () => '', render: r => (r.CAN_REROUTE
      ? <button disabled={busy === r.REF} onClick={() => reroute(r)} className="flex items-center gap-1 text-indigo-700 hover:underline disabled:opacity-40">{busy === r.REF ? <Loader2 size={11} className="animate-spin" /> : <RefreshCw size={11} />} Re-route</button> : '') }] : []),
  ]
  return (
    <div className="space-y-2 text-xs">
      <div className="text-gray-500 max-w-4xl">Every submitted request of every module on the approval engine. A request keeps the set, engine and approvers it was sent with; <b>Re-route</b> sends a waiting one to today's settings (e.g. an approver left) — its approvals start again.</div>
      {!rows ? <Spin /> : <GhTable id="requests" prefsPrefix={PREFS} exportPage={PAGE} compact wrapHeader rows={rows} columns={cols}
        rowKey={r => `${r.MODULE}-${r.REF}`} maxHeight="65vh" csvName="approval_requests" emptyText="No request yet." />}
    </div>
  )
}

// ── History ──────────────────────────────────────────────────────────────────
const summary = (what, j) => {
  if (!j) return ''
  try {
    const x = JSON.parse(j)
    if (what === 'SET') return `${x.CODE} · ${x.NAME}${x.ACTIVE === false ? ' (inactive)' : ''}: ` + (x.LEVELS || []).map(l => `L${l.LEVEL} ${l.NAME} (${(l.MOBILES || []).length})`).join(', ')
    if (what === 'FLOW') return `${x.length} row(s): ` + x.map(r => `${r.SORT}. ${r.SCOPE} · ${r.WHEN_RULE}${r.THRESHOLD != null ? ` ${r.THRESHOLD}` : ''} → ${r.ENGINE}${r.SET_ID ? ` set #${r.SET_ID} from L${r.FROM_LEVEL}` : ''}${r.ACTIVE ? '' : ' (off)'}`).join('; ')
    if (Array.isArray(x)) return `${x.length} item(s)`
    return ''
  } catch { return '' }
}

function HistoryTab() {
  const [rows, setRows] = useState(null)
  useEffect(() => { approvalsAPI.changes().then(r => setRows(r.data.data)).catch(e => { err(e, 'Could not read the history'); setRows([]) }) }, [])
  const cols = [
    { key: 'AT', label: 'WHEN' },
    { key: 'WHAT', label: 'WHAT', value: r => ({ SET: 'Set', FLOW: 'Module rows', MIGRATE: 'Made from old levels' }[r.WHAT] || r.WHAT) },
    { key: 'REF', label: 'WHICH' },
    { key: 'ACTION', label: 'ACTION' },
    { key: 'BY_NAME', label: 'BY', value: r => r.BY_NAME || r.BY_USER },
    { key: 'BEFORE', label: 'BEFORE', w: 320, value: r => summary(r.WHAT, r.BEFORE_JSON) },
    { key: 'AFTER', label: 'AFTER', w: 320, value: r => summary(r.WHAT, r.AFTER_JSON) },
    { key: 'NOTE', label: 'NOTE', w: 260 },
  ]
  return !rows ? <Spin /> : (
    <GhTable id="history" prefsPrefix={PREFS} exportPage={PAGE} compact wrapHeader rows={rows} columns={cols}
      rowKey={r => r.ID} maxHeight="65vh" csvName="approval_history" emptyText="No change yet." />
  )
}
