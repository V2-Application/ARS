import { useEffect, useMemo, useRef, useState } from 'react'
import { Store, Package, Users, Shield, Search, Plus, X, ChevronDown, Info, Eye, AlertTriangle } from 'lucide-react'
import toast from 'react-hot-toast'
import { rlsAPI } from '@/services/api'

// Settings › Row-Level Security › Data scope. A user — or everyone holding a role —
// can be limited by store hierarchy (Zone › Region › Area › State, RDC › Hub, Store)
// and product hierarchy (Segment › Division › Sub-division › MAJ_CAT). Rules of one
// side add up; the two sides combine; a side with no rule is not limited.
// Backend: app/services/rls_scope.py, /rls/scope-rules, /rls/hierarchy, /rls/scope/{user}.

const DIMS = [
  { key: 'STORE', title: 'Store scope', icon: Store, all: 'All stores', unit: 'store' },
  { key: 'PRODUCT', title: 'Product scope', icon: Package, all: 'All products', unit: 'MAJ_CAT' },
]

function ValuePicker({ options, names, selected, onChange, disabled }) {
  const [open, setOpen] = useState(false)
  const [q, setQ] = useState('')
  const ref = useRef()
  useEffect(() => {
    const h = e => { if (ref.current && !ref.current.contains(e.target)) setOpen(false) }
    document.addEventListener('mousedown', h)
    return () => document.removeEventListener('mousedown', h)
  }, [])
  const ql = q.trim().toLowerCase()
  const shown = (ql ? options.filter(o => `${o.value} ${names[o.value] || ''}`.toLowerCase().includes(ql)) : options).slice(0, 400)
  const toggle = v => onChange(selected.includes(v) ? selected.filter(x => x !== v) : [...selected, v])
  return (
    <div ref={ref} className="relative flex-1 min-w-[180px]">
      <button type="button" disabled={disabled} onClick={() => setOpen(o => !o)}
              className="input w-full flex items-center justify-between text-left disabled:opacity-50">
        <span className={`text-xs truncate ${selected.length ? 'text-gray-800' : 'text-gray-400'}`}>
          {selected.length ? `${selected.length} selected: ${selected.slice(0, 3).join(', ')}${selected.length > 3 ? '…' : ''}` : 'Pick values…'}
        </span>
        <ChevronDown size={13} className="text-gray-400 shrink-0" />
      </button>
      {open && (
        <div className="absolute z-50 mt-1 w-full min-w-[260px] bg-white border border-gray-200 rounded-lg shadow-lg">
          <div className="p-2 border-b border-gray-100 relative">
            <Search size={12} className="absolute left-4 top-1/2 -translate-y-1/2 text-gray-400" />
            <input autoFocus value={q} onChange={e => setQ(e.target.value)} placeholder="Search…"
                   className="w-full pl-6 pr-2 py-1 text-xs border border-gray-200 rounded focus:outline-none focus:border-primary-400" />
          </div>
          <div className="max-h-60 overflow-y-auto py-1">
            {shown.length === 0 && <div className="px-3 py-2 text-xs text-gray-400">No match</div>}
            {shown.map(o => (
              <label key={o.value} className="flex items-center gap-2 px-3 py-1 text-xs hover:bg-gray-50 cursor-pointer">
                <input type="checkbox" checked={selected.includes(o.value)} onChange={() => toggle(o.value)} className="rounded" />
                <span className="font-medium text-gray-800">{o.value}</span>
                {names[o.value] && <span className="text-gray-400 truncate">{names[o.value]}</span>}
                <span className="ml-auto text-[10px] text-gray-400 shrink-0">{o.count}</span>
              </label>
            ))}
          </div>
          {selected.length > 0 && (
            <div className="px-3 py-1.5 border-t border-gray-100 flex justify-between text-[11px]">
              <span className="text-gray-500">{selected.length} selected</span>
              <button type="button" onClick={() => onChange([])} className="text-primary-600 hover:underline">Clear</button>
            </div>
          )}
        </div>
      )}
    </div>
  )
}

function DimensionCard({ dim, hier, rules, canAdd, canDel, onAdd, onRemove }) {
  const [level, setLevel] = useState('')
  const [picked, setPicked] = useState([])
  const Icon = dim.icon
  const levels = hier?.levels || []
  const labelOf = Object.fromEntries(levels.map(l => [l.key, l.label]))
  useEffect(() => { if (!level && levels.length) setLevel(levels[0].key) }, [levels, level])
  useEffect(() => setPicked([]), [level])
  const mine = rules.filter(r => r.dimension === dim.key)
  const byLevel = levels.map(l => ({ ...l, rows: mine.filter(r => r.level === l.key) })).filter(l => l.rows.length)
  const add = async () => { if (await onAdd(dim.key, level, picked)) setPicked([]) }
  return (
    <div className="card p-4 space-y-3">
      <div className="flex items-center gap-2">
        <Icon size={15} className="text-primary-600" />
        <h3 className="text-[12px] font-bold text-gray-900">{dim.title}</h3>
        <span className="ml-auto text-[10px] text-gray-400">{hier ? `${hier.total} ${dim.unit}s in the master` : 'Loading…'}</span>
      </div>
      {byLevel.length === 0 ? (
        <div className="text-[11px] text-gray-500 bg-gray-50 rounded px-2.5 py-1.5">{dim.all} — no rule on this side</div>
      ) : (
        <div className="space-y-1.5">
          {byLevel.map(l => (
            <div key={l.key} className="flex flex-wrap items-center gap-1.5">
              <span className="text-[10px] font-semibold uppercase tracking-wide text-gray-400 w-24 shrink-0">{l.label}</span>
              {l.rows.map(r => (
                <span key={`${r.legacy || 'r'}-${r.id}-${r.value}`}
                      className={`inline-flex items-center gap-1 px-2 py-0.5 rounded text-[11px] font-medium ${r.legacy ? 'bg-amber-50 text-amber-800 border border-amber-200' : 'bg-primary-50 text-primary-800'}`}
                      title={r.legacy ? 'Older grant (from the previous store / region / category screens)' : (r.granted_by ? `Granted by ${r.granted_by}` : '')}>
                  {r.value}{hier?.names?.[r.value] ? ` · ${hier.names[r.value]}` : ''}
                  {r.legacy && <span className="text-[9px] uppercase">older</span>}
                  {canDel && (
                    <button type="button" onClick={() => onRemove(r)} className="hover:text-red-600" title="Remove">
                      <X size={11} />
                    </button>
                  )}
                </span>
              ))}
            </div>
          ))}
        </div>
      )}
      {canAdd && hier && (
        <div className="flex flex-wrap gap-2 items-center pt-1 border-t border-gray-100">
          <select value={level} onChange={e => setLevel(e.target.value)} className="input w-36 text-xs">
            {levels.map(l => <option key={l.key} value={l.key}>{l.label}</option>)}
          </select>
          <ValuePicker options={hier.values?.[level] || []} names={level === 'ST_CD' ? hier.names || {} : {}}
                       selected={picked} onChange={setPicked} />
          <button type="button" onClick={add} disabled={!picked.length} className="btn-primary btn-sm">
            <Plus size={12} /> Add {picked.length || ''} {labelOf[level] || ''}
          </button>
        </div>
      )}
    </div>
  )
}

function EffectiveScope({ userId, reloadKey }) {
  const [data, setData] = useState(null)
  const [show, setShow] = useState(false)
  useEffect(() => {
    let live = true
    setData(null)
    rlsAPI.userScope(userId).then(r => live && setData(r.data.data)).catch(() => {})
    return () => { live = false }
  }, [userId, reloadKey])
  if (!data) return <div className="card p-4 text-[11px] text-gray-400">Working out what this user sees…</div>
  const part = (n, total, unit) => (n == null ? `all ${total} ${unit}s` : `${n} of ${total} ${unit}s`)
  return (
    <div className="card p-4 space-y-2">
      <div className="flex items-center gap-2">
        <Eye size={15} className="text-emerald-600" />
        <h3 className="text-[12px] font-bold text-gray-900">What {data.username} sees</h3>
      </div>
      <div className="text-[12px] text-gray-800">
        {data.unlimited ? data.why : <>Sees <b>{part(data.store_count, data.store_total, 'store')}</b> and <b>{part(data.majcat_count, data.majcat_total, 'MAJ_CAT')}</b></>}
      </div>
      {data.rules.length > 0 && (
        <div className="text-[11px] text-gray-500">
          From: {data.rules.map((r, i) => <span key={i} className="mr-2">{r.level} {r.value} <span className="text-gray-400">({r.source})</span></span>)}
        </div>
      )}
      {!data.unlimited && (
        <button type="button" onClick={() => setShow(s => !s)} className="text-[11px] text-primary-600 hover:underline">
          {show ? 'Hide the list' : 'Show the stores / MAJ_CATs'}
        </button>
      )}
      {show && (
        <div className="grid grid-cols-1 md:grid-cols-2 gap-3 text-[11px]">
          <div className="max-h-48 overflow-y-auto border border-gray-100 rounded p-2">
            {data.store_count == null ? <span className="text-gray-400">Every store</span>
              : data.stores.map(s => <div key={s.ST_CD}>{s.ST_CD} <span className="text-gray-400">{s.ST_NM}</span></div>)}
          </div>
          <div className="max-h-48 overflow-y-auto border border-gray-100 rounded p-2">
            {data.majcat_count == null ? <span className="text-gray-400">Every MAJ_CAT</span>
              : data.majcats.map(m => <div key={m}>{m}</div>)}
          </div>
        </div>
      )}
    </div>
  )
}

export default function DataScopeTab({ users, roles, acc }) {
  const [kind, setKind] = useState('USER')
  const [sel, setSel] = useState(null)
  const [search, setSearch] = useState('')
  const [hier, setHier] = useState({})
  const [rules, setRules] = useState([])
  const [summary, setSummary] = useState({ USER: {}, ROLE: {} })
  const [reloadKey, setReloadKey] = useState(0)
  const [pages, setPages] = useState(null)

  useEffect(() => {
    DIMS.forEach(d => rlsAPI.hierarchy(d.key).then(r => setHier(h => ({ ...h, [d.key]: r.data.data }))).catch(() => {}))
  }, [])
  const loadSummary = () => rlsAPI.scopeSummary().then(r => setSummary(r.data.data || { USER: {}, ROLE: {} })).catch(() => {})
  useEffect(() => { loadSummary() }, [])
  useEffect(() => { rlsAPI.scopedPages().then(r => setPages(r.data.data || [])).catch(() => setPages([])) }, [])
  const loadRules = (s = sel) => {
    if (!s) return
    rlsAPI.scopeRules({ subject_type: s.kind, subject_id: s.id }).then(r => setRules(r.data.data || [])).catch(() => setRules([]))
  }
  useEffect(() => { loadRules() }, [sel])   // eslint-disable-line react-hooks/exhaustive-deps

  const list = useMemo(() => {
    const ql = search.toLowerCase()
    const src = kind === 'USER'
      ? users.map(u => ({ kind: 'USER', id: u.id, name: u.username, sub: u.full_name }))
      : roles.filter(r => r.is_active !== false).map(r => ({ kind: 'ROLE', id: r.id, name: r.role_name, sub: r.description }))
    return src.filter(x => `${x.name} ${x.sub || ''}`.toLowerCase().includes(ql))
  }, [kind, users, roles, search])

  // Admin / Super Admin: rules are kept but never limit them (role name, or undefined)
  const offFor = x => x && summary.never_limited?.[x.kind]?.[x.id]
  const selOff = offFor(sel)

  const refresh = () => { loadRules(); loadSummary(); setReloadKey(k => k + 1) }
  const add = async (dimension, level, values) => {
    try {
      const r = await rlsAPI.addScopeRules({ subject_type: sel.kind, subject_id: sel.id, dimension, level, values })
      const warning = r.data.data?.warning
      if (warning) toast(`${r.data.message}. ${warning}.`, { icon: '⚠️', duration: 8000 })
      else toast.success(r.data.message || 'Added')
      refresh()
      return true
    } catch { return false }   // api interceptor shows the reason
  }
  const remove = async (rule) => {
    try {
      if (rule.legacy) await rlsAPI.deleteLegacyGrant(rule.legacy, rule.id)
      else await rlsAPI.deleteScopeRule(rule.id)
      toast.success('Removed')
      refresh()
    } catch { /* interceptor */ }
  }

  return (
    <div className="grid grid-cols-1 lg:grid-cols-3 gap-4">
      <div className="card self-start">
        <div className="card-header space-y-2">
          <div className="flex rounded-lg border border-gray-200 overflow-hidden text-[11px] font-semibold">
            {[['USER', 'Users', Users], ['ROLE', 'Roles', Shield]].map(([k, l, I]) => (
              <button key={k} type="button" onClick={() => { setKind(k); setSel(null); setRules([]) }}
                      className={`flex-1 flex items-center justify-center gap-1 py-1.5 ${kind === k ? 'bg-primary-600 text-white' : 'bg-white text-gray-600 hover:bg-gray-50'}`}>
                <I size={12} /> {l}
              </button>
            ))}
          </div>
          <div className="relative">
            <Search size={12} className="absolute left-2.5 top-1/2 -translate-y-1/2 text-gray-400" />
            <input value={search} onChange={e => setSearch(e.target.value)} className="input pl-7" placeholder={`Filter ${kind === 'USER' ? 'users' : 'roles'}…`} />
          </div>
        </div>
        <div className="max-h-[480px] overflow-y-auto divide-y">
          {list.map(x => {
            const n = summary[x.kind]?.[x.id] || 0
            const off = offFor(x)
            return (
              <button key={`${x.kind}-${x.id}`} type="button" onClick={() => setSel(x)}
                      className={`w-full flex items-center gap-2.5 px-3 py-2 text-left hover:bg-gray-50 ${sel?.kind === x.kind && sel?.id === x.id ? 'bg-primary-50 border-l-2 border-primary-600' : ''}`}>
                {x.kind === 'USER' ? <Users size={13} className="text-gray-400" /> : <Shield size={13} className="text-gray-400" />}
                <div className="min-w-0 flex-1">
                  <div className="text-[11px] font-semibold truncate">{x.name}</div>
                  {x.sub && <div className="text-[10px] text-gray-500 truncate">{x.sub}</div>}
                </div>
                {off ? (
                  <span className="text-[10px] px-1.5 rounded bg-amber-100 text-amber-800 whitespace-nowrap"
                        title={`${off}: never limited${n ? ` — its ${n} scope rule(s) do not apply` : ''}`}>
                    {n ? `${n} not applied` : 'unlimited'}
                  </span>
                ) : (
                  <span className={`text-[10px] px-1.5 rounded ${n ? 'bg-primary-100 text-primary-700' : 'text-gray-300'}`}
                        title={n ? `${n} scope rule(s)` : 'No rules — sees everything'}>{n || 'all'}</span>
                )}
              </button>
            )
          })}
        </div>
      </div>

      <div className="lg:col-span-2 space-y-4">
        {!sel ? (
          <div className="card p-10 text-center text-gray-400 space-y-2">
            <Store size={30} className="mx-auto opacity-20" />
            <div className="text-[11px]">Pick a user or a role to limit the stores and products they see.</div>
            <div className="text-[10px] max-w-md mx-auto">
              A role's rules apply to everyone holding it. Values of one side add up (Zone EAST + Hub DL01);
              store and product sides combine. No rule on a side = all of it. Admin and Super Admin are never limited.
            </div>
          </div>
        ) : (
          <>
            <div className="flex items-center gap-2 text-[12px]">
              <b className="text-gray-900">Data scope: {sel.name}</b>
              <span className="text-[10px] px-1.5 py-0.5 rounded bg-gray-100 text-gray-500">{sel.kind === 'USER' ? 'User' : 'Role — applies to all its users'}</span>
            </div>
            {selOff && (
              <div className="flex items-start gap-2 rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-[11px] text-amber-900">
                <AlertTriangle size={14} className="shrink-0 mt-px text-amber-600" />
                <div>
                  {sel.kind === 'USER' ? (
                    <><b>{sel.name}</b> has the <b>{selOff}</b> role, which is never limited. Rules saved here are
                      kept, but they take effect only once {sel.name} no longer holds that role (Settings › Users).</>
                  ) : (
                    <><b>{selOff}</b> is never limited. Rules saved on this role are kept but do not apply to anyone.</>
                  )}
                </div>
              </div>
            )}
            {DIMS.map(d => (
              <DimensionCard key={d.key} dim={d} hier={hier[d.key]} rules={rules}
                             canAdd={acc.create} canDel={acc.del} onAdd={add} onRemove={remove} />
            ))}
            {sel.kind === 'USER' && <EffectiveScope userId={sel.id} reloadKey={reloadKey} />}
            <div className="flex items-start gap-2 text-[10px] text-gray-500">
              <Info size={12} className="shrink-0 mt-px" />
              <div>
                Scope limits what a user sees, and exports, on these pages. Calculations (MSA, listing,
                allocation) still work on the whole company.
                {pages && (
                  <div className="mt-1 flex flex-wrap gap-1">
                    {pages.map(p => (
                      <span key={`${p.module}-${p.page}`} className="px-1.5 py-0.5 rounded bg-gray-100 text-gray-600"
                            title={`Applies the ${p.scoped.map(d => d.toLowerCase()).join(' and ')} scope`}>
                        {p.module} › {p.page}
                      </span>
                    ))}
                  </div>
                )}
              </div>
            </div>
          </>
        )}
      </div>
    </div>
  )
}
