import { useEffect, useMemo, useState } from 'react'
import {
  Plus, Shield, Check, X, ChevronDown, Pencil, Trash2, EyeOff, Search, Power, Info, Lock,
} from 'lucide-react'
import { rolesAPI } from '@/services/api'
import toast from 'react-hot-toast'
import { confirmDialog } from '@/components/ui/ConfirmDialog'
import useAuthStore from '@/store/authStore'
import { navItems, SECTIONS } from '@/components/layout/navRegistry'

// The grid comes from GET /roles/access-catalog (backend app/security/access_registry.py):
// one card per sidebar father menu, one row per page, one column per action the
// page offers. A new page / action declared there shows up here by itself.

// Sidebar icons for the cards and rows (labels / codes come from the catalog)
const MODULE_ICON = Object.fromEntries([
  ...navItems.map(i => [i.module, i.icon]),
  ...SECTIONS.map(s => [s.permission, s.icon]),
])
const PAGE_ICON = Object.fromEntries([
  ...navItems.map(i => [`${i.module}|${i.label}`, i.icon]),
  ...SECTIONS.flatMap(s => s.items.map(i => [`${s.permission}|${i.label}`, i.icon])),
])

function Switch({ on, onClick, title, disabled }) {
  return (
    <button
      type="button"
      onClick={onClick}
      title={title}
      aria-pressed={on}
      disabled={disabled}
      className={`w-9 h-5 rounded-full transition-colors shrink-0 relative disabled:opacity-50 ${on ? 'bg-primary-600' : 'bg-gray-300'}`}
    >
      <span className={`absolute top-0.5 w-4 h-4 rounded-full bg-white shadow transition-all ${on ? 'left-4' : 'left-0.5'}`} />
    </button>
  )
}

// One tick in the grid. `missing` = the code is new in this build and the server
// hasn't restarted since (startup creates it), so it can't be granted yet.
function Tick({ code, on, onToggle, title, dim, missing, readOnly }) {
  if (!code) return <span className="text-gray-300 select-none" title="This page has no such action">–</span>
  return (
    <input
      type="checkbox"
      checked={on}
      disabled={missing || readOnly}
      onChange={() => onToggle(code)}
      title={missing ? `${title}\n${code} — new; created when the server restarts` : `${title}\n${code}`}
      className={`rounded text-primary-600 w-4 h-4 cursor-pointer disabled:cursor-not-allowed ${dim ? 'opacity-50' : ''} ${missing ? 'opacity-30' : ''}`}
    />
  )
}

// ── Module card: Module access switch + page × action grid ──────────────────
function ModuleCard({ mod, open, onOpen, rolePerms, onToggle, onSetMany, cat, readOnly, filter }) {
  const { code: moduleCode, title, pages } = mod
  const Icon = MODULE_ICON[moduleCode] || Shield
  const has = c => rolePerms.includes(c)
  const usable = c => c && !cat.missing.has(c)
  const codes = [...new Set([moduleCode, ...pages.flatMap(p => Object.values(p.actions))])].filter(usable)
  const granted = codes.filter(has).length
  const moduleOn = has(moduleCode) || !usable(moduleCode)
  const allOn = codes.length > 0 && granted === codes.length
  const extraKeys = [...new Set(pages.flatMap(p => Object.keys(p.actions)))].filter(a => !cat.standardKeys.has(a))
  const q = filter.trim().toLowerCase()
  const shown = q ? pages.filter(p => `${title} ${p.label} ${Object.values(p.actions).join(' ')}`.toLowerCase().includes(q)) : pages
  if (q && !shown.length && !title.toLowerCase().includes(q)) return null
  const isOpen = open || !!q

  // pages that open with the same VIEW code share one tick
  const sharedWith = (code, label) => pages.filter(p => p.label !== label && Object.values(p.actions).includes(code)).map(p => p.label)

  // ticking an action ticks the page's View too — the action does nothing on a hidden page
  const toggleAction = (p, code) => {
    const view = p.actions.VIEW
    if (!has(code) && view && usable(view) && !has(view) && code !== view) onSetMany([code, view], true)
    else onToggle(code)
  }
  const rowCodes = p => Object.values(p.actions).filter(usable)

  return (
    <div className={`border rounded-xl overflow-hidden ${moduleOn ? 'border-gray-200' : 'border-dashed border-gray-300'}`}>
      <div
        role="button"
        tabIndex={0}
        aria-expanded={isOpen}
        onClick={onOpen}
        onKeyDown={e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); onOpen() } }}
        className="w-full flex items-center gap-3 px-4 py-2.5 bg-gray-50 hover:bg-gray-100 transition-colors cursor-pointer"
      >
        <div className={`w-7 h-7 rounded-lg flex items-center justify-center shrink-0 ${moduleOn ? 'bg-primary-100' : 'bg-gray-200'}`}>
          <Icon size={14} className={moduleOn ? 'text-primary-600' : 'text-gray-400'} />
        </div>
        <div className="flex-1 min-w-0">
          <div className={`text-sm font-semibold truncate ${moduleOn ? 'text-gray-800' : 'text-gray-400'}`}>{title}</div>
          <div className="text-[10px] text-gray-400">
            {pages.length} page{pages.length === 1 ? '' : 's'}
            {!moduleOn && ' · hidden from sidebar'}
          </div>
        </div>
        <span className={`text-xs font-medium px-2 py-0.5 rounded-full ${granted > 0 ? 'bg-primary-100 text-primary-700' : 'bg-gray-200 text-gray-500'}`}>
          {granted}/{codes.length}
        </span>
        {usable(moduleCode) && (
          <div className="flex items-center gap-1.5" onClick={e => e.stopPropagation()}>
            <span className="text-[10px] text-gray-500 hidden sm:inline">Module access</span>
            <Switch on={moduleOn} onClick={() => onToggle(moduleCode)} disabled={readOnly}
                    title={moduleOn ? 'Hide this menu from the role' : 'Show this menu to the role'} />
          </div>
        )}
        <ChevronDown size={14} className={`text-gray-400 transition-transform shrink-0 ${isOpen ? 'rotate-180' : ''}`} />
      </div>

      {isOpen && (
        <div className="p-3 space-y-2 bg-white">
          {!moduleOn && (
            <div className="flex items-center gap-2 text-[11px] text-amber-700 bg-amber-50 border border-amber-200 rounded-lg px-3 py-1.5">
              <EyeOff size={13} className="shrink-0" />
              Module access is off, so this menu is hidden for the role. The ticks below take effect once it is on.
            </div>
          )}
          <div className="overflow-x-auto">
            <table className="w-full text-xs">
              <thead>
                <tr className="text-[10px] uppercase tracking-wide text-gray-400 border-b border-gray-100">
                  <th className="text-left font-semibold py-1.5 pr-2">Page</th>
                  {cat.standard.map(a => <th key={a.key} className="font-semibold px-2 py-1.5 w-16 text-center">{a.label}</th>)}
                  {extraKeys.length > 0 && <th className="text-left font-semibold px-2 py-1.5">Other actions</th>}
                  <th className="w-12 text-right font-semibold py-1.5">
                    {!readOnly && codes.length > 0 && (
                      <button type="button" onClick={() => onSetMany(codes, !allOn)}
                              className="normal-case tracking-normal text-[11px] text-primary-600 hover:underline">
                        {allOn ? 'Clear all' : 'All'}
                      </button>
                    )}
                  </th>
                </tr>
              </thead>
              <tbody>
                {shown.map(p => {
                  const PIcon = PAGE_ICON[`${moduleCode}|${p.label}`] || Shield
                  const view = p.actions.VIEW
                  const viewOn = !view || has(view)
                  const rc = rowCodes(p)
                  const rowAll = rc.length > 0 && rc.every(has)
                  const shared = view ? sharedWith(view, p.label) : []
                  return (
                    <tr key={p.label} className="border-b border-gray-50 hover:bg-gray-50/60">
                      <td className="py-1.5 pr-2">
                        <div className="flex items-center gap-2 min-w-0">
                          <PIcon size={13} className="shrink-0 text-gray-400" />
                          <span className={`font-medium truncate ${p.menu ? 'text-gray-700' : 'text-gray-500 italic'}`}
                                title={p.menu ? '' : 'A tab inside a page, not a menu item'}>{p.label}</span>
                          {shared.length > 0 && (
                            <span className="text-[10px] px-1.5 rounded bg-sky-50 text-sky-600 shrink-0"
                                  title={`Same View permission (${view}) as: ${shared.join(', ')} — one tick for all`}>shared</span>
                          )}
                        </div>
                      </td>
                      {!view ? (
                        <td colSpan={cat.standard.length + (extraKeys.length ? 1 : 0)} className="px-2 py-1.5 text-[11px] text-gray-400">
                          {p.superadmin_only
                            ? <span className="inline-flex items-center gap-1"><Lock size={11} /> Super admin only</span>
                            : 'Opens with Module access'}
                        </td>
                      ) : (
                        <>
                          {cat.standard.map(a => (
                            <td key={a.key} className="px-2 py-1.5 text-center">
                              <Tick code={p.actions[a.key]} on={has(p.actions[a.key])} missing={cat.missing.has(p.actions[a.key])}
                                    onToggle={c => toggleAction(p, c)} readOnly={readOnly}
                                    dim={!moduleOn || (a.key !== 'VIEW' && !viewOn)}
                                    title={`${p.label} › ${p.labels?.[a.key] || a.label}${p.hints?.[a.key] ? ` — ${p.hints[a.key]}` : ''}`} />
                              {/* the page's own word for the action, e.g. Delete = "Close rows" */}
                              {p.actions[a.key] && p.labels?.[a.key] && (
                                <div className="text-[9px] leading-tight text-gray-400 mt-0.5 truncate max-w-[72px] mx-auto"
                                     title={p.hints?.[a.key] || ''}>{p.labels[a.key]}</div>
                              )}
                            </td>
                          ))}
                          {extraKeys.length > 0 && (
                            <td className="px-2 py-1.5">
                              <div className="flex flex-wrap gap-1.5">
                                {extraKeys.filter(k => p.actions[k]).map(k => {
                                  const c = p.actions[k]
                                  const label = p.labels?.[k] || cat.labels[k] || p.hints?.[k] || k
                                  return (
                                    <label key={k} className={`inline-flex items-center gap-1 px-1.5 py-0.5 rounded border ${has(c) ? 'border-primary-300 bg-primary-50 text-primary-800' : 'border-gray-200 text-gray-600'}`}>
                                      <Tick code={c} on={has(c)} missing={cat.missing.has(c)} onToggle={cc => toggleAction(p, cc)}
                                            readOnly={readOnly} dim={!moduleOn || !viewOn}
                                            title={`${p.label} › ${label}${p.hints?.[k] ? ` — ${p.hints[k]}` : ''}`} />
                                      <span className="text-[11px]" title={p.hints?.[k] || ''}>{label}</span>
                                    </label>
                                  )
                                })}
                              </div>
                            </td>
                          )}
                        </>
                      )}
                      <td className="py-1.5 text-right">
                        {!readOnly && rc.length > 1 && (
                          <input type="checkbox" checked={rowAll} onChange={() => onSetMany(rc, !rowAll)}
                                 title={rowAll ? 'Clear every action on this page' : 'Tick every action on this page'}
                                 className="rounded text-gray-400 w-3.5 h-3.5" />
                        )}
                      </td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
        </div>
      )}
    </div>
  )
}

// ── Codes in the DB that no page of this build declares ─────────────────────
function UnusedCard({ unused, open, onOpen, rolePerms, onToggle, onSetMany, readOnly }) {
  const held = unused.filter(u => rolePerms.includes(u.code))
  return (
    <div className="border border-dashed border-gray-300 rounded-xl overflow-hidden">
      <div role="button" tabIndex={0} onClick={onOpen}
           onKeyDown={e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); onOpen() } }}
           className="w-full flex items-center gap-3 px-4 py-2.5 bg-gray-50 hover:bg-gray-100 cursor-pointer">
        <div className="w-7 h-7 rounded-lg flex items-center justify-center shrink-0 bg-gray-200">
          <Info size={14} className="text-gray-500" />
        </div>
        <div className="flex-1 min-w-0">
          <div className="text-sm font-semibold text-gray-600">Not used by this build</div>
          <div className="text-[10px] text-gray-400">{unused.length} permission{unused.length === 1 ? '' : 's'} in the database that no page here checks</div>
        </div>
        <span className={`text-xs font-medium px-2 py-0.5 rounded-full ${held.length ? 'bg-amber-100 text-amber-700' : 'bg-gray-200 text-gray-500'}`}>
          {held.length}/{unused.length}
        </span>
        <ChevronDown size={14} className={`text-gray-400 transition-transform shrink-0 ${open ? 'rotate-180' : ''}`} />
      </div>
      {open && (
        <div className="p-3 space-y-2 bg-white">
          <div className="flex items-start justify-between gap-3 text-[11px] text-gray-500">
            <span>Left over from older menus, or checked by another server that shares this database.
              Ticking them changes nothing in this build; they are never deleted automatically.</span>
            {!readOnly && held.length > 0 && (
              <button type="button" onClick={() => onSetMany(held.map(u => u.code), false)}
                      className="text-primary-600 hover:underline shrink-0">Clear from role</button>
            )}
          </div>
          <div className="grid grid-cols-1 md:grid-cols-2 gap-1.5">
            {unused.map(u => (
              <label key={u.code} className="flex items-center gap-2 px-2.5 py-1.5 rounded-lg border border-gray-100 text-gray-500">
                <input type="checkbox" checked={rolePerms.includes(u.code)} disabled={readOnly}
                       onChange={() => onToggle(u.code)} className="rounded shrink-0" />
                <span className="min-w-0">
                  <span className="block text-xs truncate">{u.name}</span>
                  <span className="block text-[10px] text-gray-400 truncate">{u.code}</span>
                </span>
              </label>
            ))}
          </div>
        </div>
      )}
    </div>
  )
}

// ── Main Page ─────────────────────────────────────────────────────────────────
export default function RolesPage() {
  const [roles, setRoles] = useState([])
  const [catalog, setCatalog] = useState(null)
  const [loading, setLoading] = useState(true)
  const [selectedRole, setSelectedRole] = useState(null)
  const [rolePerms, setRolePerms] = useState([])
  const [saving, setSaving] = useState(false)
  const [showCreate, setShowCreate] = useState(false)
  const [editRole, setEditRole] = useState(null)
  const [filter, setFilter] = useState('')
  const can = useAuthStore(s => s.can)
  const canTick = can('ADMIN_ROLES', 'EDIT')         // Roles › Edit = ADMIN_PERMS_MANAGE
  const canStatus = can('ADMIN_ROLES', 'STATUS')

  const load = async () => {
    setLoading(true)
    try {
      const [r, c] = await Promise.allSettled([rolesAPI.list({ include_inactive: true }), rolesAPI.accessCatalog()])
      if (r.status === 'fulfilled') {
        const list = r.value.data.data || []
        setRoles(list)
        // Keep the open role's name/description fresh after an edit
        setSelectedRole(sel => (sel ? list.find(x => x.id === sel.id) || null : sel))
      }
      if (c.status === 'fulfilled') setCatalog(c.value.data.data || null)
    } finally { setLoading(false) }
  }

  useEffect(() => { load() }, [])

  const cat = useMemo(() => catalog && ({
    ...catalog,
    standardKeys: new Set(catalog.standard.map(a => a.key)),
    missing: new Set(catalog.missing || []),
  }), [catalog])

  const deleteRole = async (role) => {
    if (!await confirmDialog({
      tone: 'danger',
      title: `Delete role "${role.role_name}"?`,
      body: 'Its permission assignments are removed too. This cannot be undone. '
          + 'A role still assigned to users cannot be deleted — make it inactive instead.',
      confirmLabel: 'Delete role',
    })) return
    try {
      await rolesAPI.delete(role.id)
      toast.success(`Role "${role.role_name}" deleted`)
      setSelectedRole(null)
      setRolePerms([])
      load()
    } catch { /* api interceptor already shows the reason */ }
  }

  const setActive = async (role, on) => {
    if (!on && !await confirmDialog({
      tone: 'danger',
      title: `Make role "${role.role_name}" inactive?`,
      body: 'Users who hold it lose its permissions at their next click. They keep the role, '
          + 'so making it active again gives everything back. It can no longer be given to new users while inactive.',
      confirmLabel: 'Make inactive',
    })) return
    try {
      await rolesAPI.update(role.id, { is_active: on })
      toast.success(`Role "${role.role_name}" is ${on ? 'active' : 'inactive'}`)
      load()
    } catch { /* api interceptor already shows the reason */ }
  }

  const selectRole = (role) => {
    setSelectedRole(role)
    setRolePerms(role.permissions || [])
  }

  const togglePerm = (code) => {
    setRolePerms(rp => rp.includes(code) ? rp.filter(c => c !== code) : [...rp, code])
  }
  const setMany = (codes, on) => {
    setRolePerms(rp => on ? [...new Set([...rp, ...codes])] : rp.filter(c => !codes.includes(c)))
  }

  const [openMods, setOpenMods] = useState(() => new Set())
  const toggleOpen = (key) => setOpenMods(s => {
    const n = new Set(s)
    n.has(key) ? n.delete(key) : n.add(key)
    return n
  })

  const dirty = selectedRole && [...rolePerms].sort().join() !== [...(selectedRole.permissions || [])].sort().join()

  const savePerms = async () => {
    if (!selectedRole) return
    setSaving(true)
    try {
      await rolesAPI.assignPermissions(selectedRole.id, { permission_codes: rolePerms })
      toast.success('Permissions saved')
      load()
    } catch (e) {
      toast.error(e.response?.data?.detail || 'Save failed')
    } finally { setSaving(false) }
  }

  const modules = cat?.modules || []
  const modulesOn = modules.filter(m => cat.missing.has(m.code) || rolePerms.includes(m.code)).length
  const activeRoles = roles.filter(r => r.is_active)
  const inactiveRoles = roles.filter(r => !r.is_active)

  const roleButton = (r) => (
    <button
      key={r.id}
      onClick={() => selectRole(r)}
      className={`w-full flex items-center gap-3 px-4 py-3 text-left hover:bg-gray-50 transition-colors ${selectedRole?.id === r.id ? 'bg-primary-50 border-l-2 border-primary-600' : ''} ${r.is_active ? '' : 'opacity-60'}`}
    >
      <Shield size={15} className={selectedRole?.id === r.id ? 'text-primary-600' : 'text-gray-400'} />
      <div className="min-w-0 flex-1">
        <div className="text-sm font-medium text-gray-900 truncate">{r.role_name}</div>
        <div className="text-xs text-gray-400 truncate">{r.description || 'No description'}</div>
      </div>
      {!r.is_active && <span className="text-[10px] px-1.5 py-0.5 rounded bg-gray-100 text-gray-500 shrink-0">Inactive</span>}
    </button>
  )

  return (
    <div className="space-y-5">
      <div className="flex items-center justify-between">
        <div>
          <h1 className="text-2xl font-bold text-gray-900">Roles & Permissions</h1>
          <p className="text-gray-500 text-sm mt-0.5">Per page: View · Add · Edit · Delete · Active / Inactive, and any other action the page has</p>
        </div>
        <button onClick={() => setShowCreate(true)} className="btn-primary"><Plus size={16} /> Create Role</button>
      </div>

      <div className="grid grid-cols-1 lg:grid-cols-4 gap-5">
        {/* ── Role List ── */}
        <div className="card self-start">
          <div className="card-header"><h3 className="font-semibold">Roles</h3></div>
          <div className="divide-y">
            {loading && !roles.length ? (
              <div className="p-4 text-gray-400 text-sm">Loading...</div>
            ) : activeRoles.map(roleButton)}
            {inactiveRoles.length > 0 && (
              <>
                <div className="px-4 py-1.5 text-[10px] font-semibold uppercase tracking-wide text-gray-400 bg-gray-50">
                  Inactive ({inactiveRoles.length})
                </div>
                {inactiveRoles.map(roleButton)}
              </>
            )}
          </div>
        </div>

        {/* ── Permission Panel ── */}
        <div className="lg:col-span-3 card flex flex-col">
          <div className="card-header flex items-center justify-between gap-3">
            <div className="flex items-center gap-2 min-w-0">
              <h3 className="font-semibold truncate">
                {selectedRole ? `Permissions: ${selectedRole.role_name}` : 'Select a role'}
              </h3>
              {selectedRole && (
                <span className="text-xs text-gray-500 shrink-0">{rolePerms.length} granted</span>
              )}
              {selectedRole?.is_system_role && (
                <span className="text-[11px] px-2 py-0.5 rounded-full bg-gray-100 text-gray-500 shrink-0"
                      title="Built-in roles can't be renamed, deactivated or deleted">
                  System role
                </span>
              )}
              {selectedRole && !selectedRole.is_active && (
                <span className="text-[11px] px-2 py-0.5 rounded-full bg-amber-100 text-amber-700 shrink-0"
                      title="Grants nothing to its users until made active again">
                  Inactive
                </span>
              )}
            </div>
            {selectedRole && (
              <div className="flex items-center gap-2 shrink-0">
                {!selectedRole.is_system_role && (
                  <>
                    <button onClick={() => setEditRole(selectedRole)} className="btn-secondary btn-sm">
                      <Pencil size={14} /> Edit
                    </button>
                    {canStatus && (
                      <button onClick={() => setActive(selectedRole, !selectedRole.is_active)}
                              className={`btn-secondary btn-sm ${selectedRole.is_active ? 'text-amber-700 hover:bg-amber-50' : 'text-emerald-700 hover:bg-emerald-50'}`}>
                        <Power size={14} /> {selectedRole.is_active ? 'Make inactive' : 'Make active'}
                      </button>
                    )}
                    <button onClick={() => deleteRole(selectedRole)}
                            className="btn-secondary btn-sm text-red-600 hover:bg-red-50">
                      <Trash2 size={14} /> Delete
                    </button>
                  </>
                )}
                {canTick && (
                  <button onClick={savePerms} disabled={saving || !dirty} className="btn-primary btn-sm">
                    <Check size={14} /> {saving ? 'Saving...' : dirty ? 'Save' : 'Saved'}
                  </button>
                )}
              </div>
            )}
          </div>

          {selectedRole && cat ? (
            <div className="p-4 space-y-3 overflow-y-auto max-h-[calc(100vh-220px)]">
              <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-gray-500">
                <span>
                  <b className="text-gray-700">{modulesOn}</b> of {modules.length} sidebar modules visible to this role.
                  Ticking an action ticks the page's <b>View</b> too; "–" = the page has no such action.
                  {!canTick && <span className="text-amber-700"> Read only — ticking needs Roles › Edit.</span>}
                </span>
                <span className="flex items-center gap-3 shrink-0">
                  <span className="relative">
                    <Search size={12} className="absolute left-2 top-1/2 -translate-y-1/2 text-gray-400" />
                    <input value={filter} onChange={e => setFilter(e.target.value)} placeholder="Find a page or code"
                           className="pl-6 pr-2 py-1 text-xs border border-gray-200 rounded-md w-44 focus:outline-none focus:border-primary-400" />
                  </span>
                  <button type="button" className="text-primary-600 hover:underline"
                          onClick={() => setOpenMods(new Set([...modules.map(m => m.code), 'unused']))}>Expand all</button>
                  <button type="button" className="text-primary-600 hover:underline"
                          onClick={() => setOpenMods(new Set())}>Collapse all</button>
                </span>
              </div>
              {cat.missing.size > 0 && (
                <div className="flex items-center gap-2 text-[11px] text-sky-700 bg-sky-50 border border-sky-200 rounded-lg px-3 py-1.5">
                  <Info size={13} className="shrink-0" />
                  {cat.missing.size} new permission{cat.missing.size === 1 ? '' : 's'} (greyed out) will be created when the server next restarts.
                </div>
              )}

              {modules.map(mod => (
                <ModuleCard key={mod.code} mod={mod} open={openMods.has(mod.code)} onOpen={() => toggleOpen(mod.code)}
                  rolePerms={rolePerms} onToggle={togglePerm} onSetMany={setMany} cat={cat}
                  readOnly={!canTick} filter={filter} />
              ))}

              {cat.unused.length > 0 && !filter && (
                <UnusedCard unused={cat.unused} open={openMods.has('unused')} onOpen={() => toggleOpen('unused')}
                  rolePerms={rolePerms} onToggle={togglePerm} onSetMany={setMany} readOnly={!canTick} />
              )}
            </div>
          ) : (
            <div className="flex-1 flex flex-col items-center justify-center py-20 text-gray-400 gap-2">
              <Shield size={36} strokeWidth={1} />
              <p className="text-sm">{selectedRole ? 'Loading permissions…' : 'Select a role from the left to manage its permissions'}</p>
            </div>
          )}
        </div>
      </div>

      {showCreate && (
        <RoleModal onClose={() => setShowCreate(false)} onSaved={() => { setShowCreate(false); load() }} />
      )}
      {editRole && (
        <RoleModal role={editRole} onClose={() => setEditRole(null)} onSaved={() => { setEditRole(null); load() }} />
      )}
    </div>
  )
}

// ── Create / Edit Role Modal ──────────────────────────────────────────────────
function RoleModal({ role, onClose, onSaved }) {
  const isEdit = !!role
  const [name, setName] = useState(role?.role_name || '')
  const [desc, setDesc] = useState(role?.description || '')
  const [saving, setSaving] = useState(false)

  const handleSubmit = async (e) => {
    e.preventDefault()
    if (!name.trim()) return toast.error('Role name required')
    setSaving(true)
    try {
      if (isEdit) {
        await rolesAPI.update(role.id, { role_name: name.trim(), description: desc })
        toast.success('Role updated')
      } else {
        await rolesAPI.create({ role_name: name.trim(), description: desc })
        toast.success('Role created')
      }
      onSaved()
    } catch { /* api interceptor already shows the reason */ }
    finally { setSaving(false) }
  }

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40">
      <div className="bg-white rounded-xl shadow-xl w-full max-w-md m-4">
        <div className="flex items-center justify-between px-6 py-4 border-b">
          <h2 className="text-lg font-semibold">{isEdit ? 'Edit Role' : 'Create Role'}</h2>
          <button onClick={onClose} className="p-1 hover:bg-gray-100 rounded-lg"><X size={18} /></button>
        </div>
        <form onSubmit={handleSubmit} className="p-6 space-y-4">
          <div>
            <label className="label">Role Name*</label>
            <input value={name} onChange={e => setName(e.target.value)} className="input" required placeholder="e.g. Planner" />
          </div>
          <div>
            <label className="label">Description</label>
            <input value={desc} onChange={e => setDesc(e.target.value)} className="input" placeholder="Short description" />
          </div>
          <div className="flex justify-end gap-3">
            <button type="button" onClick={onClose} className="btn-secondary">Cancel</button>
            <button type="submit" disabled={saving} className="btn-primary">
              {isEdit ? (saving ? 'Saving...' : 'Save') : (saving ? 'Creating...' : 'Create')}
            </button>
          </div>
        </form>
      </div>
    </div>
  )
}
