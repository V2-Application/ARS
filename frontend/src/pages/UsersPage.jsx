/**
 * Settings › Users.
 * - Email is not unique (several users may share a mail box); the mobile number is.
 * - Extra fields (Department, Designation, Location … added under "Fields", no code change):
 *   text fields suggest the values already saved (with how many users have each), a value that
 *   differs only in capitals / spaces is saved in the saved spelling, a look-alike gets a
 *   "Did you mean"; choice fields take only their listed values; a saved value can be renamed for
 *   every user at once (Fields › Values).
 * - The list is the shared table (GhTable): search, filters that cascade, columns, Export.
 *   Export ▾ shows only with can(PAGE, 'EXPORT') — GhTable checks it through exportPage={PAGE}
 *   (Settings → Roles › Users › Export CSV).
 */
import { useEffect, useMemo, useRef, useState } from 'react'
import {
  Plus, Unlock, Edit2, X, Trash2, SlidersHorizontal, ArrowUp, ArrowDown, Eye, EyeOff, ListChecks, Loader2,
} from 'lucide-react'
import { usersAPI, rolesAPI } from '@/services/api'
import toast from 'react-hot-toast'
import { confirmDialog } from '@/components/ui/ConfirmDialog'
import useAuthStore from '@/store/authStore'
import { GhTable } from '@/components/reports/GhTable'
import { fmtDateTime } from '@/utils/istTime'

const PAGE = 'ADMIN_USERS'
const PREFS = 'usersPage.table.'
const TYPE_LABEL = { text: 'Text', choice: 'Choice', number: 'Number', date: 'Date' }
const TYPE_HELP = {
  text: 'Typing suggests the values already saved, so everyone spells them the same',
  choice: 'Only the listed values can be picked',
  number: 'A number (1,200.50 is saved as 1200.5)',
  date: 'A date',
}
const EMPTY_FIELDS = { fields: [], suggestions: {}, types: TYPE_HELP }

const fold = (s) => String(s ?? '').split(/\s+/).filter(Boolean).join(' ')
// every date/time on screen is IST, one format (start dossier rule 2026-10-17)
const when = (iso) => fmtDateTime(iso, { seconds: false, fallback: '' })
const users_ = (n) => `${n} user${n === 1 ? '' : 's'}`

// a saved value that looks like what was typed (Accts ~ Acct's, Mangaer ~ Manager)
function editDistance(a, b) {
  const m = a.length, n = b.length
  if (Math.abs(m - n) > 2) return 99
  let prev = Array.from({ length: n + 1 }, (_, j) => j)
  for (let i = 1; i <= m; i++) {
    const cur = [i]
    for (let j = 1; j <= n; j++) cur[j] = Math.min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (a[i - 1] === b[j - 1] ? 0 : 1))
    prev = cur
  }
  return prev[n]
}
const squash = (s) => s.toLowerCase().replace(/[^a-z0-9]/g, '')
function lookAlike(value, saved) {
  const v = fold(value)
  if (!v || saved.some(s => s.value.toLowerCase() === v.toLowerCase())) return null
  const sv = squash(v), lim = Math.max(1, Math.floor(v.length / 5))
  return saved.find(s => sv && squash(s.value) === sv)
    || saved.find(s => editDistance(s.value.toLowerCase(), v.toLowerCase()) <= lim) || null
}

// ── text box that offers the saved values ──────────────────────────────────
function SuggestInput({ id, value, onChange, saved, required, placeholder, same }) {
  const [open, setOpen] = useState(false)
  const [hi, setHi] = useState(-1)
  const v = fold(value).toLowerCase()
  const list = useMemo(() => saved.filter(s => !v || s.value.toLowerCase().includes(v)).slice(0, 80), [saved, v])
  const exact = v ? saved.find(s => s.value.toLowerCase() === v) : null
  const alike = !exact && v ? lookAlike(value, saved) : null
  // the "new value / did you mean" line: not while saved values that match are listed, not for `same`
  const hint = v && !exact && !(open && list.length) && v !== (same || '').toLowerCase()
  const pick = (s) => { onChange(s.value); setOpen(false); setHi(-1) }
  const onKey = (e) => {
    if (e.key === 'ArrowDown') { e.preventDefault(); setOpen(true); setHi(h => Math.min(h + 1, list.length - 1)) }
    else if (e.key === 'ArrowUp') { e.preventDefault(); setHi(h => Math.max(h - 1, 0)) }
    else if (e.key === 'Enter' && open && hi >= 0 && list[hi]) { e.preventDefault(); pick(list[hi]) }
    else if (e.key === 'Escape' && open) { e.stopPropagation(); setOpen(false) }
  }
  const onBlur = () => setTimeout(() => {
    setOpen(false)
    if (exact && exact.value !== value) onChange(exact.value)        // same value → the saved spelling
    else if (value && value !== fold(value)) onChange(fold(value))    // stray spaces
  }, 120)
  return (
    <div className="relative">
      <input id={id} value={value} required={required} autoComplete="off" placeholder={placeholder}
        role="combobox" aria-expanded={open} aria-autocomplete="list"
        onChange={e => { onChange(e.target.value); setOpen(true); setHi(-1) }}
        onFocus={() => setOpen(true)} onBlur={onBlur} onKeyDown={onKey} className="input" />
      {open && list.length > 0 && (
        <div role="listbox" className="absolute z-30 left-0 right-0 top-full mt-1 max-h-52 overflow-auto bg-white border border-gray-200 rounded-lg shadow-lg text-xs">
          <div className="px-2 py-1 text-[10px] text-gray-400 border-b border-gray-100 sticky top-0 bg-white">
            Saved values — pick one so everyone spells it the same
          </div>
          {list.map((s, i) => (
            <button type="button" key={s.value} role="option" aria-selected={i === hi}
              onMouseDown={e => { e.preventDefault(); pick(s) }}
              className={`w-full flex items-center gap-2 px-2 py-1.5 text-left ${i === hi ? 'bg-primary-50' : 'hover:bg-gray-50'} ${exact?.value === s.value ? 'font-semibold' : ''}`}>
              <span className="flex-1 truncate">{s.value}</span>
              <span className="text-gray-400 shrink-0">{users_(s.count)}</span>
            </button>
          ))}
        </div>
      )}
      {hint && (
        <div className="mt-0.5 text-[10px] leading-tight">
          {alike
            ? <span className="text-amber-700">Did you mean{' '}
                <button type="button" className="underline font-semibold" onMouseDown={e => { e.preventDefault(); pick(alike) }}>{alike.value}</button>
                {' '}({users_(alike.count)})?</span>
            : <span className="text-gray-400">New value — no user has it yet</span>}
        </div>
      )}
      {exact && exact.value !== fold(value) && (
        <div className="mt-0.5 text-[10px] text-sky-700">Saved as “{exact.value}” — the spelling {users_(exact.count)} already have</div>
      )}
    </div>
  )
}

function FieldInput({ field, value, onChange, saved }) {
  const id = `uf_${field.field_key}`
  const t = field.field_type
  if (t === 'choice') {
    const odd = value && !field.options.some(o => o === value)
    return (
      <select id={id} value={value} onChange={e => onChange(e.target.value)} className="input" required={field.is_required}>
        <option value="">{field.is_required ? '— pick —' : '— none —'}</option>
        {field.options.map(o => <option key={o} value={o}>{o}</option>)}
        {odd && <option value={value}>{value} (not a choice any more)</option>}
      </select>
    )
  }
  if (t === 'date') return <input id={id} type="date" value={value} onChange={e => onChange(e.target.value)} className="input" required={field.is_required} />
  if (t === 'number') return <input id={id} inputMode="decimal" value={value} onChange={e => onChange(e.target.value)} className="input" required={field.is_required} />
  return <SuggestInput id={id} value={value} onChange={onChange} saved={saved || []} required={field.is_required} />
}

// ── page ────────────────────────────────────────────────────────────────────
export default function UsersPage() {
  const can = useAuthStore(s => s.can)
  const canFields = can(PAGE, 'FIELDS')
  const [users, setUsers] = useState([])
  const [roles, setRoles] = useState([])
  const [fd, setFd] = useState(EMPTY_FIELDS)
  const [loading, setLoading] = useState(true)
  const [modal, setModal] = useState(null) // null | 'create' | {editing user}
  const [showFields, setShowFields] = useState(false)

  const loadFields = async () => {
    try { const r = await usersAPI.fields(); setFd(r.data.data || EMPTY_FIELDS) } catch { /* toast by api */ }
  }
  const load = async () => {
    setLoading(true)
    try {
      const [u, r, f] = await Promise.allSettled([usersAPI.list({ page_size: 1000 }), rolesAPI.list(), usersAPI.fields()])
      if (u.status === 'fulfilled') setUsers(u.value.data.data?.users || [])
      if (r.status === 'fulfilled') setRoles(r.value.data.data || [])
      if (f.status === 'fulfilled') setFd(f.value.data.data || EMPTY_FIELDS)
    } finally { setLoading(false) }
  }
  useEffect(() => { load() }, [])

  const activeFields = useMemo(() => fd.fields.filter(f => f.is_active), [fd])
  const tableFields = useMemo(() => activeFields.filter(f => f.show_in_table), [activeFields])

  const handleUnlock = async (id) => {
    try { await usersAPI.unlock(id); toast.success('User unlocked'); load() } catch { /* toast by api */ }
  }
  const handleDelete = async (id, username) => {
    if (!await confirmDialog({ tone: 'danger', title: `Delete user "${username}"?`, body: 'This cannot be undone.', confirmLabel: 'Delete user' })) return
    try { await usersAPI.delete(id); toast.success('User deleted'); load() } catch { /* toast by api */ }
  }

  const rows = useMemo(() => users.map(u => ({
    ...u,
    STATUS: !u.is_active ? 'Inactive' : u.is_locked ? 'Locked' : 'Active',
    ROLES: (u.roles || []).join(', '),
    ...Object.fromEntries(tableFields.map(f => [`F_${f.field_key}`, u.fields?.[f.field_key] ?? ''])),
  })), [users, tableFields])

  const columns = useMemo(() => [
    { key: 'username', label: 'USERNAME', render: u => <span className="font-medium text-gray-900">{u.username}</span> },
    { key: 'full_name', label: 'FULL NAME' },
    { key: 'mobile_no', label: 'MOBILE NO', tip: 'Unique — no two users may have the same mobile number' },
    { key: 'email', label: 'EMAIL', cls: 'text-gray-500', tip: 'Not unique — users may share a mail box' },
    { key: 'employee_code', label: 'EMPLOYEE CODE' },
    ...tableFields.map(f => ({
      key: `F_${f.field_key}`, label: f.label.toUpperCase(), align: f.field_type === 'number' ? 'right' : undefined,
      tip: `Extra field · ${TYPE_LABEL[f.field_type] || f.field_type}${f.is_required ? ' · required' : ''} (Fields)`,
    })),
    {
      key: 'ROLES', label: 'ROLES', w: 260, wrap: true,
      render: u => (
        <div className="flex flex-wrap gap-1">
          {(u.roles || []).map(r => <span key={r} className="badge-primary">{r}</span>)}
        </div>
      ),
    },
    {
      key: 'STATUS', label: 'STATUS',
      render: u => (u.STATUS === 'Locked' ? <span className="badge-danger">Locked</span>
        : u.STATUS === 'Active' ? <span className="badge-success">Active</span> : <span className="badge-gray">Inactive</span>),
    },
    { key: 'last_login', label: 'LAST LOGIN', value: u => when(u.last_login), sortValue: u => u.last_login || '' },
    {
      key: '_act', label: 'ACTIONS', nofilter: true, noexport: true, value: () => '',
      render: u => (
        <div className="flex gap-1">
          <button onClick={() => setModal(u)} className="btn-ghost btn-sm p-1" title="Edit" aria-label={`Edit ${u.username}`}><Edit2 size={14} /></button>
          {u.is_locked && (
            <button onClick={() => handleUnlock(u.id)} className="btn-ghost btn-sm p-1 text-amber-600" title="Unlock" aria-label={`Unlock ${u.username}`}><Unlock size={14} /></button>
          )}
          {u.username !== 'superadmin' && (
            <button onClick={() => handleDelete(u.id, u.username)} className="btn-ghost btn-sm p-1 text-red-500" title="Delete" aria-label={`Delete ${u.username}`}><Trash2 size={14} /></button>
          )}
        </div>
      ),
    },
  ], [tableFields])   // eslint-disable-line react-hooks/exhaustive-deps

  return (
    <div className="space-y-5">
      <div className="flex items-center justify-between">
        <div>
          <h1 className="text-2xl font-bold text-gray-900">Users</h1>
          <p className="text-gray-500 text-sm mt-0.5">Manage system users and access</p>
        </div>
        <div className="flex gap-2">
          {canFields && (
            <button onClick={() => setShowFields(true)} className="btn-secondary" title="Add or change the extra user details (Department, Designation …)">
              <SlidersHorizontal size={16} /> Fields
            </button>
          )}
          <button onClick={() => setModal('create')} className="btn-primary"><Plus size={16} /> Add User</button>
        </div>
      </div>

      {loading && !users.length
        ? <div className="flex items-center gap-2 text-sm text-gray-500 py-10 justify-center"><Loader2 size={16} className="animate-spin" /> Loading users…</div>
        : (
          <GhTable id="users" prefsPrefix={PREFS} exportPage={PAGE} rows={rows} columns={columns} stickyFirst
            rowKey={u => u.id} csvName="users" maxHeight="70vh" emptyText="No users found"
            rowClass={u => (u.STATUS === 'Inactive' ? 'text-gray-400' : '')}
            toolbar={<span className="text-xs text-gray-500">{users.length} user(s){activeFields.length ? ` · extra fields: ${activeFields.map(f => f.label).join(', ')}` : ''}</span>} />
        )}

      {modal && (
        <UserModal user={modal === 'create' ? null : modal} roles={roles} users={users} fields={activeFields} suggestions={fd.suggestions}
          canFields={canFields} onManageFields={() => setShowFields(true)}
          onClose={() => setModal(null)} onSaved={() => { setModal(null); load() }} />
      )}
      {showFields && (
        <FieldsModal data={fd} users={users} onClose={() => setShowFields(false)} onChanged={async () => { await loadFields(); load() }} />
      )}
    </div>
  )
}

// open dialogs, newest last — Esc closes only the top one (Fields opened from the user form)
const dialogStack = []
function Dialog({ title, sub, onClose, wide, size, children, foot }) {
  const width = wide || size === 'lg' ? 'max-w-6xl' : size === 'md' ? 'max-w-4xl' : 'max-w-2xl'
  const closeRef = useRef(onClose)
  closeRef.current = onClose
  useEffect(() => {
    const me = {}
    dialogStack.push(me)
    const onKey = (e) => { if (e.key === 'Escape' && dialogStack[dialogStack.length - 1] === me) closeRef.current() }
    window.addEventListener('keydown', onKey)
    return () => {
      window.removeEventListener('keydown', onKey)
      const i = dialogStack.indexOf(me)
      if (i >= 0) dialogStack.splice(i, 1)
    }
  }, [])
  return (
    <div className="fixed inset-0 z-[70] bg-black/40 flex items-center justify-center p-4">
      <div className={`bg-white rounded-xl shadow-xl w-full ${width} max-h-[92vh] flex flex-col`}>
        <div className="flex items-start justify-between px-6 py-4 border-b">
          <div>
            <h2 className="text-lg font-semibold">{title}</h2>
            {sub && <p className="text-xs text-gray-500 mt-0.5">{sub}</p>}
          </div>
          <button onClick={onClose} className="p-1 hover:bg-gray-100 rounded-lg" aria-label="Close"><X size={18} /></button>
        </div>
        <div className="px-6 py-4 overflow-auto flex-1">{children}</div>
        {foot && <div className="flex justify-end gap-3 px-6 py-3 border-t">{foot}</div>}
      </div>
    </div>
  )
}

// ── add / edit a user ───────────────────────────────────────────────────────
function UserModal({ user, roles, users, fields, suggestions, canFields, onManageFields, onClose, onSaved }) {
  const [picking, setPicking] = useState(false)
  const isEdit = !!user?.id
  const [form, setForm] = useState({
    username: user?.username || '',
    full_name: user?.full_name || '',
    email: user?.email || '',
    mobile_no: user?.mobile_no || '',
    employee_code: user?.employee_code || '',
    password: '',
    role_ids: roles.filter(r => (user?.roles || []).includes(r.role_code)).map(r => r.id),
    is_active: user?.is_active ?? true,
  })
  const [extra, setExtra] = useState(() => Object.fromEntries(fields.map(f => [f.field_key, user?.fields?.[f.field_key] || ''])))
  // a field added while the form is open (Fields) shows up empty
  useEffect(() => {
    setExtra(x => ({ ...Object.fromEntries(fields.map(f => [f.field_key, ''])), ...x }))
  }, [fields])
  const [saving, setSaving] = useState(false)
  // switching an existing user on / off is Settings → Roles › Users › Active / Inactive
  const canStatus = useAuthStore(s => s.can)('ADMIN_USERS', 'STATUS') || !isEdit

  const update = (k, v) => setForm(f => ({ ...f, [k]: v }))
  const toggleRole = (rid) => {
    setForm(f => ({
      ...f,
      role_ids: f.role_ids.includes(rid) ? f.role_ids.filter(x => x !== rid) : [...f.role_ids, rid],
    }))
  }

  const handleSubmit = async (e) => {
    e.preventDefault()
    const payload = {
      ...form,
      fields: Object.fromEntries(fields.map(f => [f.field_key, fold(extra[f.field_key])])),
    }
    if (!isEdit && !form.password) return toast.error('Password required for new user')
    setSaving(true)
    try {
      if (isEdit) {
        if (!payload.password) delete payload.password
        await usersAPI.update(user.id, payload)
        toast.success('User updated')
      } else {
        await usersAPI.create(payload)
        toast.success('User created')
      }
      onSaved()
    } catch { /* the API's message is shown by the api toast */ } finally { setSaving(false) }
  }

  return (
    <Dialog title={isEdit ? 'Edit User' : 'Create User'} onClose={onClose}>
      <form id="user-form" onSubmit={handleSubmit} className="space-y-4">
        <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
          <div>
            <label className="label" htmlFor="u_username">Username*</label>
            <input id="u_username" value={form.username} onChange={e => update('username', e.target.value)} className="input" required disabled={isEdit} />
          </div>
          <div>
            <label className="label" htmlFor="u_full_name">Full Name</label>
            <input id="u_full_name" value={form.full_name} onChange={e => update('full_name', e.target.value)} className="input" />
          </div>
          <div>
            <label className="label" htmlFor="u_email">Email</label>
            <input id="u_email" type="email" value={form.email} onChange={e => update('email', e.target.value)} className="input" />
            <div className="text-[10px] text-gray-400 mt-0.5">May be the same as another user's</div>
          </div>
          <div>
            <label className="label" htmlFor="u_mobile">Mobile No*</label>
            <input id="u_mobile" value={form.mobile_no} onChange={e => update('mobile_no', e.target.value)} className="input" required placeholder="10 digit mobile number" />
            <div className="text-[10px] text-gray-400 mt-0.5">Unique — one user per mobile number</div>
          </div>
          <div>
            <label className="label" htmlFor="u_emp">Employee Code</label>
            <input id="u_emp" value={form.employee_code} onChange={e => update('employee_code', e.target.value)} className="input" />
          </div>
        </div>

        <div className="border-t pt-3">
          <div className="flex items-center justify-between mb-2">
            <span className="label !mb-0">More details</span>
            {canFields && (
              <button type="button" onClick={onManageFields} className="text-xs text-primary-600 hover:underline flex items-center gap-1">
                <SlidersHorizontal size={12} /> Add / change fields
              </button>
            )}
          </div>
          {fields.length === 0
            ? <div className="text-xs text-gray-400">No extra fields yet{canFields ? ' — add Department, Designation … with “Add / change fields”' : ''}.</div>
            : (
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
                {fields.map(f => (
                  <div key={f.field_key}>
                    <label className="label" htmlFor={`uf_${f.field_key}`} title={TYPE_HELP[f.field_type]}>{f.label}{f.is_required ? '*' : ''}</label>
                    <FieldInput field={f} value={extra[f.field_key] ?? ''} saved={suggestions?.[f.field_key]}
                      onChange={v => setExtra(x => ({ ...x, [f.field_key]: v }))} />
                  </div>
                ))}
              </div>
            )}
        </div>

        <div className="border-t pt-3">
          <label className="label" htmlFor="u_pw">{isEdit ? 'New Password (leave blank to keep)' : 'Password*'}</label>
          <input id="u_pw" type="password" value={form.password} onChange={e => update('password', e.target.value)} className="input" autoComplete="new-password" />
        </div>
        <div>
          <div className="flex items-center justify-between">
            <span className="label !mb-0">Roles ({form.role_ids.length})</span>
            <button type="button" onClick={() => setPicking(true)} className="btn-secondary btn-sm">
              <ListChecks size={14} /> {form.role_ids.length ? 'Change roles' : 'Choose roles'}
            </button>
          </div>
          <div className="flex flex-wrap gap-1.5 mt-2 min-h-[28px] p-1.5 rounded-lg border border-dashed border-gray-200">
            {form.role_ids.length === 0 && <span className="text-xs text-gray-400 px-1 py-0.5">No role yet — Choose roles</span>}
            {roles.filter(r => form.role_ids.includes(r.id))
              .sort((a, b) => a.role_name.localeCompare(b.role_name))
              .map(r => (
                <span key={r.id} title={[r.role_code, r.description].filter(Boolean).join(' — ')}
                  className="inline-flex items-center gap-1 pl-2 pr-1 py-0.5 text-xs rounded-full bg-primary-50 text-primary-700 border border-primary-200">
                  {r.role_name}
                  <button type="button" onClick={() => toggleRole(r.id)} className="rounded-full hover:bg-primary-100 p-0.5" aria-label={`Remove role ${r.role_name}`}><X size={11} /></button>
                </span>
              ))}
          </div>
        </div>
        <label className={`flex items-center gap-2 text-sm ${canStatus ? '' : 'text-gray-400'}`}
          title={canStatus ? '' : "Your role can't activate / deactivate users (Users › Active / Inactive in Settings → Roles)"}>
          <input type="checkbox" checked={form.is_active} disabled={!canStatus}
            onChange={e => update('is_active', e.target.checked)} className="rounded" /> Active
        </label>
      </form>
      <div className="flex justify-end gap-3 pt-4">
        <button type="button" onClick={onClose} className="btn-secondary">Cancel</button>
        <button type="submit" form="user-form" disabled={saving} className="btn-primary">{saving ? 'Saving...' : isEdit ? 'Update User' : 'Create User'}</button>
      </div>
      {picking && (
        <RolePicker roles={roles} users={users} selected={form.role_ids} who={form.username || 'the new user'}
          onClose={() => setPicking(false)}
          onApply={ids => { update('role_ids', ids); setPicking(false) }} />
      )}
    </Dialog>
  )
}

// header tick: every shown role on (or, when all shown are on, off) — roles outside the filter keep theirs
function PickAll({ shownRef, sel, setSel }) {
  const shown = shownRef.current || []
  const n = shown.reduce((a, r) => a + (sel.has(r.id) ? 1 : 0), 0)
  const all = shown.length > 0 && n === shown.length
  return (
    <input type="checkbox" aria-label="Pick every shown role / clear them" checked={all} disabled={!shown.length}
      ref={el => { if (el) el.indeterminate = n > 0 && !all }}
      title={all ? `Clear the ${shown.length} shown role(s)` : `Pick all ${shown.length} shown role(s)`}
      onChange={() => setSel(s => {
        const next = new Set(s)
        shown.forEach(r => (all ? next.delete(r.id) : next.add(r.id)))
        return next
      })}
      onClick={e => e.stopPropagation()} />
  )
}

// ── pick roles: the shared table with search / filters, tick boxes, users per role ──
function RolePicker({ roles, users, selected, who, onClose, onApply }) {
  const [sel, setSel] = useState(() => new Set(selected))
  const [onlySel, setOnlySel] = useState(false)
  const [usersOf, setUsersOf] = useState(null)      // role whose users are open
  // search + filters start empty every time the window opens (a picker, not a saved report view)
  const [q, setQ] = useState('')
  const [filters, setFilters] = useState({})
  const shownRef = useRef([])
  const holders = useMemo(() => {
    const m = {}
    users.forEach(u => (u.roles || []).forEach(c => { (m[c] = m[c] || []).push(u) }))
    return m
  }, [users])
  // picked roles first when the window opens (no jumping while ticking)
  const ordered = useMemo(() => {
    const first = new Set(selected)
    return [...roles].sort((a, b) => (first.has(b.id) - first.has(a.id)) || a.role_name.localeCompare(b.role_name))
  }, [roles, selected])
  const rows = useMemo(() => ordered
    .filter(r => !onlySel || sel.has(r.id))
    .map(r => ({ ...r, PICKED: sel.has(r.id) ? 'Picked' : '', TYPE: r.is_system_role ? 'System' : 'Custom', USERS: (holders[r.role_code] || []).length })),
  [ordered, onlySel, sel, holders])
  const toggle = (id) => setSel(s => { const n = new Set(s); n.has(id) ? n.delete(id) : n.add(id); return n })
  const picked = roles.filter(r => sel.has(r.id)).sort((a, b) => a.role_name.localeCompare(b.role_name))
  const changed = picked.length !== selected.length || picked.some(r => !selected.includes(r.id))

  const columns = [
    {
      key: 'PICKED', label: 'PICK', head: <PickAll shownRef={shownRef} sel={sel} setSel={setSel} />, w: 44,
      render: r => <input type="checkbox" checked={sel.has(r.id)} onChange={() => toggle(r.id)} onClick={e => e.stopPropagation()} aria-label={`Pick ${r.role_name}`} />,
    },
    { key: 'role_name', label: 'ROLE', render: r => <span className={sel.has(r.id) ? 'font-semibold text-primary-700' : 'text-gray-900'}>{r.role_name}</span> },
    { key: 'role_code', label: 'CODE', cls: 'font-mono text-[11px] text-gray-500' },
    { key: 'description', label: 'WHAT IT IS FOR', w: 280, wrap: true },
    { key: 'TYPE', label: 'TYPE', tip: 'System roles come with ARS; Custom ones were added in Settings → Roles' },
    {
      key: 'USERS', label: 'USERS', align: 'right', tip: 'Users who have this role now — click to see them',
      render: r => <span onClick={e => e.stopPropagation()}><CountLink n={r.USERS} onOpen={() => setUsersOf(r)} title={`Users with the role ${r.role_name}`} /></span>,
    },
  ]
  return (
    <Dialog size="lg" title={`Roles for ${who}`} onClose={onClose}
      sub="Tick the roles, or click a row. Search and the column filters narrow the list; the header tick picks every shown role."
      foot={(
        <>
          <span className="mr-auto text-xs text-gray-500 self-center">{picked.length} of {roles.length} role(s) picked{changed ? ' · not applied yet' : ''}</span>
          <button type="button" onClick={onClose} className="btn-secondary">Cancel</button>
          <button type="button" onClick={() => onApply(picked.map(r => r.id))} className="btn-primary">Use {picked.length} role{picked.length === 1 ? '' : 's'}</button>
        </>
      )}>
      <div className="space-y-2">
        <div className="flex flex-wrap items-center gap-1.5 min-h-[30px] p-1.5 rounded-lg bg-gray-50 border border-gray-200">
          <span className="text-xs font-semibold text-gray-600 mr-1">Picked ({picked.length})</span>
          {picked.length === 0 && <span className="text-xs text-gray-400">none</span>}
          {picked.map(r => (
            <span key={r.id} className="inline-flex items-center gap-1 pl-2 pr-1 py-0.5 text-xs rounded-full bg-primary-50 text-primary-700 border border-primary-200">
              {r.role_name}
              <button type="button" onClick={() => toggle(r.id)} className="rounded-full hover:bg-primary-100 p-0.5" aria-label={`Remove ${r.role_name}`}><X size={11} /></button>
            </span>
          ))}
          {picked.length > 0 && <button type="button" onClick={() => setSel(new Set())} className="ml-auto text-xs text-gray-500 hover:underline">Clear all</button>}
        </div>
        <GhTable id="role-picker" prefsPrefix={PREFS} exportPage={PAGE} rows={rows} columns={columns} displayFrom="users"
          rowKey={r => r.id} csvName="roles" maxHeight="48vh" onRowClick={r => toggle(r.id)}
          search={q} onSearch={setQ} filters={filters} onFilters={setFilters}
          rowClass={r => (sel.has(r.id) ? 'bg-primary-50/60' : '')}
          emptyText={onlySel ? 'No role picked yet' : 'No role'}
          toolbar={shownRows => {
            shownRef.current = shownRows
            return (
              <label className="flex items-center gap-1.5 text-xs text-gray-600">
                <input type="checkbox" checked={onlySel} onChange={e => setOnlySel(e.target.checked)} /> Only picked
              </label>
            )
          }} />
      </div>
      {usersOf && (
        <UsersWindow title={`Users with the role ${usersOf.role_name}`} rows={holders[usersOf.role_code] || []}
          csv={`users_role_${usersOf.role_code.toLowerCase()}`} onClose={() => setUsersOf(null)} />
      )}
    </Dialog>
  )
}

// ── Fields: add / change / order / hide / delete, saved values ─────────────
// a count above 0 opens just those rows (Table Standard 7.7); 0 stays plain text
function CountLink({ n, onOpen, title }) {
  if (!n) return <span className="text-gray-400">0</span>
  return <button type="button" onClick={onOpen} title={title} className="text-primary-700 hover:underline tabular-nums font-medium">{n}</button>
}

// the users behind a count (Table Standard 7.7)
function UsersWindow({ title, rows, extra, csv, onClose }) {
  const columns = [
    { key: 'username', label: 'USERNAME', render: u => <span className="font-medium text-gray-900">{u.username}</span> },
    { key: 'full_name', label: 'FULL NAME' },
    { key: 'mobile_no', label: 'MOBILE NO' },
    { key: 'email', label: 'EMAIL' },
    ...(extra ? [extra] : []),
    { key: 'ROLES', label: 'ROLES', value: u => (u.roles || []).join(', ') },
    { key: 'STATUS', label: 'STATUS', value: u => (!u.is_active ? 'Inactive' : u.is_locked ? 'Locked' : 'Active') },
  ]
  return (
    <Dialog size="md" title={title} sub={`${rows.length} user(s)`} onClose={onClose}>
      <GhTable id="count-users" prefsPrefix={PREFS} exportPage={PAGE} rows={rows} columns={columns} displayFrom="users"
        rowKey={u => u.id} csvName={csv || 'users'} maxHeight="55vh" emptyText="No user" />
    </Dialog>
  )
}

// who has a value in a field, or one value
function WhoWindow({ field, value, users, onClose }) {
  const k = field.field_key
  const rows = users.filter(u => {
    const v = u.fields?.[k]
    return value == null ? !!v : (v || '').toLowerCase() === value.toLowerCase()
  })
  return (
    <UsersWindow title={value == null ? `Users with a ${field.label}` : `Users with ${field.label} = “${value}”`}
      rows={rows} csv={`users_${k.toLowerCase()}`} onClose={onClose}
      extra={{ key: 'VAL', label: field.label.toUpperCase(), value: u => u.fields?.[k] ?? '' }} />
  )
}

function FieldsModal({ data, users, onClose, onChanged }) {
  const [form, setForm] = useState(null)        // null | 'new' | field
  const [valuesOf, setValuesOf] = useState(null) // field_key
  const [who, setWho] = useState(null)           // { field, value } — the users behind a count
  const [busy, setBusy] = useState(false)
  const fields = data.fields
  const savedOf = (f) => data.suggestions?.[f.field_key] || []

  const run = async (fn, ok) => {
    setBusy(true)
    try { const r = await fn(); if (ok) toast.success(typeof ok === 'function' ? ok(r) : ok); await onChanged(); return true }
    catch { return false }       // the API's message is shown by the api toast
    finally { setBusy(false) }
  }
  const move = (f, dir) => {
    const ids = fields.map(x => x.id)
    const i = ids.indexOf(f.id), j = i + dir
    if (j < 0 || j >= ids.length) return
    ;[ids[i], ids[j]] = [ids[j], ids[i]]
    run(() => usersAPI.orderFields(ids))
  }
  const del = async (f) => {
    if (!await confirmDialog({
      tone: 'danger', title: `Delete the field "${f.label}"?`,
      body: f.used_by
        ? `${users_(f.used_by)} have a value in it — those values are removed too. This cannot be undone.`
        : 'No user has a value in it.',
      footnote: f.used_by ? 'To keep the values, Hide the field instead.' : undefined,
      confirmLabel: 'Delete field',
    })) return
    if (valuesOf === f.field_key) setValuesOf(null)
    run(() => usersAPI.deleteField(f.id), `Field "${f.label}" deleted`)
  }

  const columns = [
    { key: 'label', label: 'FIELD', render: f => <span><b className={f.is_active ? '' : 'text-gray-400'}>{f.label}</b> <span className="text-[10px] text-gray-400 font-mono">{f.field_key}</span></span> },
    { key: 'field_type', label: 'TYPE', value: f => TYPE_LABEL[f.field_type] + (f.field_type === 'choice' ? ` (${f.options.length})` : ''), tip: 'Text suggests saved values; Choice takes only its list' },
    { key: 'is_required', label: 'REQUIRED', value: f => (f.is_required ? 'Yes' : '') },
    { key: 'show_in_table', label: 'IN LIST', value: f => (f.show_in_table ? 'Yes' : ''), tip: 'Shown as a column in the user list' },
    { key: 'is_active', label: 'STATUS', value: f => (f.is_active ? 'Shown' : 'Hidden'), tip: 'Hidden: not asked in the user form, values kept' },
    {
      key: 'used_by', label: 'USERS', align: 'right', tip: 'Users who have a value in this field — click to see them',
      render: f => (f.is_active
        ? <CountLink n={f.used_by} onOpen={() => setWho({ field: f, value: null })} title={`Users with a ${f.label}`} />
        : <span title="Hidden field — show it again to see who has a value">{f.used_by}</span>),
    },
    {
      key: 'n_values', label: 'VALUES', align: 'right', tip: 'Different values saved — click to see them',
      value: f => savedOf(f).filter(s => s.count > 0).length,
      render: f => <CountLink n={savedOf(f).filter(s => s.count > 0).length} title={`Saved values of ${f.label}`}
        onOpen={() => { setForm(null); setValuesOf(f.field_key) }} />,
    },
    { key: 'updated', label: 'CHANGED', w: 150, value: f => [f.updated_by, when(f.updated_at)].filter(Boolean).join(' · ') },
    {
      key: '_act', label: 'ACTIONS', nofilter: true, noexport: true, value: () => '',
      render: f => {
        const i = fields.findIndex(x => x.id === f.id)
        return (
          <div className="flex items-center gap-0.5">
            <button disabled={busy || i === 0} onClick={() => move(f, -1)} className="btn-ghost btn-sm p-1 disabled:opacity-25" title="Move up (order in the form and the list)" aria-label={`Move ${f.label} up`}><ArrowUp size={13} /></button>
            <button disabled={busy || i === fields.length - 1} onClick={() => move(f, 1)} className="btn-ghost btn-sm p-1 disabled:opacity-25" title="Move down" aria-label={`Move ${f.label} down`}><ArrowDown size={13} /></button>
            <button disabled={busy} onClick={() => { setValuesOf(null); setForm(f) }} className="btn-ghost btn-sm p-1" title="Change" aria-label={`Change ${f.label}`}><Edit2 size={13} /></button>
            <button disabled={busy} onClick={() => { setForm(null); setValuesOf(f.field_key) }} className="btn-ghost btn-sm p-1 text-sky-700" title="Saved values — rename one for every user" aria-label={`Saved values of ${f.label}`}><ListChecks size={13} /></button>
            <button disabled={busy} onClick={() => run(() => usersAPI.updateField(f.id, { is_active: !f.is_active }), f.is_active ? `"${f.label}" hidden — values kept` : `"${f.label}" shown again`)}
              className="btn-ghost btn-sm p-1 text-gray-500" title={f.is_active ? 'Hide (not asked any more, values kept)' : 'Show again'} aria-label={`${f.is_active ? 'Hide' : 'Show'} ${f.label}`}>
              {f.is_active ? <EyeOff size={13} /> : <Eye size={13} />}
            </button>
            <button disabled={busy} onClick={() => del(f)} className="btn-ghost btn-sm p-1 text-red-500" title="Delete the field and its values" aria-label={`Delete ${f.label}`}><Trash2 size={13} /></button>
          </div>
        )
      },
    },
  ]
  const valuesField = fields.find(f => f.field_key === valuesOf)

  return (
    <Dialog wide title="User fields" onClose={onClose}
      sub="Extra details asked for every user. Text fields suggest the values already saved, so everyone picks the same spelling.">
      <div className="space-y-3 text-sm">
        {form
          ? <FieldForm key={form === 'new' ? 'new' : form.id} field={form === 'new' ? null : form} saved={form === 'new' ? [] : savedOf(form)} busy={busy}
              onCancel={() => setForm(null)}
              onSave={async (body) => {
                const ok = await run(() => (form === 'new' ? usersAPI.createField(body) : usersAPI.updateField(form.id, body)),
                  form === 'new' ? `Field "${body.label}" added` : `Field "${body.label}" saved`)
                if (ok) setForm(null)
              }} />
          : (
            <button onClick={() => { setValuesOf(null); setForm('new') }} className="btn-primary btn-sm"><Plus size={14} /> Add field</button>
          )}
        <GhTable id="fields" prefsPrefix={PREFS} exportPage={PAGE} rows={fields} columns={columns} displayFrom="users"
          rowKey={f => f.id} csvName="user_fields" maxHeight="34vh"
          rowClass={f => (f.field_key === valuesOf || (form && form !== 'new' && form.id === f.id) ? 'bg-primary-50/60' : !f.is_active ? 'text-gray-400' : '')}
          emptyText="No extra fields — Add field to start (e.g. Department)" />
        {valuesField && (
          <ValuesPanel key={valuesField.field_key} field={valuesField} values={savedOf(valuesField)} busy={busy}
            onClose={() => setValuesOf(null)} onWho={(value) => setWho({ field: valuesField, value })}
            onRename={(from, to) => run(() => usersAPI.renameValue(valuesField.id, from, to), r => r.data?.message || 'Renamed')} />
        )}
      </div>
      {who && <WhoWindow field={who.field} value={who.value} users={users} onClose={() => setWho(null)} />}
    </Dialog>
  )
}

function FieldForm({ field, saved, busy, onCancel, onSave }) {
  const [f, setF] = useState({
    label: field?.label || '',
    field_type: field?.field_type || 'text',
    options: (field?.options || []).join('\n'),
    is_required: !!field?.is_required,
    show_in_table: field ? !!field.show_in_table : true,
    is_active: field ? !!field.is_active : true,
  })
  const set = (k, v) => setF(x => ({ ...x, [k]: v }))
  const typeChanged = field && field.field_type !== f.field_type
  const submit = (e) => {
    e.preventDefault()
    const body = { ...f, label: fold(f.label) }
    if (body.field_type !== 'choice') delete body.options
    onSave(body)
  }
  return (
    <form onSubmit={submit} className="border border-primary-200 bg-primary-50/40 rounded-lg p-3 space-y-3">
      <div className="font-semibold text-gray-800">{field ? `Change field “${field.label}”` : 'Add a field'}</div>
      <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
        <div>
          <label className="label" htmlFor="ff_label">Field name*</label>
          <input id="ff_label" autoFocus value={f.label} onChange={e => set('label', e.target.value)} className="input" required minLength={2} maxLength={100} placeholder="e.g. Department" />
        </div>
        <div>
          <label className="label" htmlFor="ff_type">Type</label>
          <select id="ff_type" value={f.field_type} onChange={e => set('field_type', e.target.value)} className="input">
            {Object.keys(TYPE_LABEL).map(t => <option key={t} value={t}>{TYPE_LABEL[t]}</option>)}
          </select>
          <div className="text-[10px] text-gray-500 mt-0.5">{TYPE_HELP[f.field_type]}</div>
        </div>
      </div>
      {f.field_type === 'choice' && (
        <div>
          <div className="flex items-center justify-between">
            <label className="label" htmlFor="ff_opts">Choices* — one per line</label>
            {saved.length > 0 && (
              <button type="button" className="text-xs text-primary-600 hover:underline"
                onClick={() => set('options', [...new Set([...f.options.split('\n').map(fold).filter(Boolean), ...saved.map(s => s.value)])].join('\n'))}>
                Add the saved values ({saved.length})
              </button>
            )}
          </div>
          <textarea id="ff_opts" rows={5} value={f.options} onChange={e => set('options', e.target.value)} className="input font-mono text-xs" required placeholder={'Planning\nMerchandising\nIT'} />
        </div>
      )}
      {typeChanged && (
        <div className="text-xs text-amber-800 bg-amber-50 border border-amber-200 rounded p-2">
          Changing the type checks every saved value first: if any does not fit {TYPE_LABEL[f.field_type]}, nothing changes and the message names them.
        </div>
      )}
      <div className="flex flex-wrap gap-4 text-sm">
        <label className="flex items-center gap-2"><input type="checkbox" checked={f.is_required} onChange={e => set('is_required', e.target.checked)} className="rounded" /> Required</label>
        <label className="flex items-center gap-2"><input type="checkbox" checked={f.show_in_table} onChange={e => set('show_in_table', e.target.checked)} className="rounded" /> Column in the user list</label>
        {field && <label className="flex items-center gap-2"><input type="checkbox" checked={f.is_active} onChange={e => set('is_active', e.target.checked)} className="rounded" /> Shown (untick = hidden, values kept)</label>}
      </div>
      <div className="flex justify-end gap-2">
        <button type="button" onClick={onCancel} className="btn-secondary btn-sm">Cancel</button>
        <button type="submit" disabled={busy} className="btn-primary btn-sm">{busy ? 'Saving…' : field ? 'Save field' : 'Add field'}</button>
      </div>
    </form>
  )
}

function ValuesPanel({ field, values, busy, onClose, onRename, onWho }) {
  const [from, setFrom] = useState('')
  const [to, setTo] = useState('')
  const others = values.filter(v => v.value !== from && v.count > 0)
  const go = async (e) => {
    e.preventDefault()
    if (!from || !fold(to)) return
    const n = values.find(v => v.value === from)?.count || 0
    if (!await confirmDialog({ tone: 'warn', title: `Change "${from}" to "${fold(to)}"?`, body: `For ${users_(n)}.`, confirmLabel: 'Change' })) return
    await onRename(from, fold(to))
    setFrom(''); setTo('')
  }
  const columns = [
    { key: 'value', label: 'VALUE', render: v => <span className={v.value === from ? 'font-semibold' : ''}>{v.value}</span> },
    { key: 'count', label: 'USERS', align: 'right', tip: 'Users who have this value — click to see them',
      render: v => <CountLink n={v.count} onOpen={() => onWho(v.value)} title={`Users with ${field.label} = ${v.value}`} /> },
    {
      key: '_act', label: 'RENAME', nofilter: true, noexport: true, value: () => '',
      render: v => (v.count > 0
        ? <button disabled={busy} onClick={() => { setFrom(v.value); setTo(v.value) }} className="text-xs text-primary-600 hover:underline">Rename for {users_(v.count)}</button>
        : <span className="text-[10px] text-gray-400">choice, not used yet</span>),
    },
  ]
  return (
    <div className="border border-sky-200 rounded-lg p-3 space-y-2">
      <div className="flex items-center justify-between">
        <div>
          <div className="font-semibold text-gray-800">Saved values of “{field.label}”</div>
          <div className="text-xs text-gray-500">Two spellings of one thing (Accts / Accounts)? Rename one to the other — every user who has it changes at once.</div>
        </div>
        <button onClick={onClose} className="p-1 hover:bg-gray-100 rounded" aria-label="Close saved values"><X size={15} /></button>
      </div>
      {from && (
        <form onSubmit={go} className="flex flex-wrap items-end gap-2 bg-sky-50 rounded p-2">
          <div className="text-xs">Change <b>“{from}”</b> to</div>
          <div className="w-64">
            {field.field_type === 'choice'
              ? (
                <select value={to} onChange={e => setTo(e.target.value)} className="input" aria-label="New value">
                  {field.options.map(o => <option key={o} value={o}>{o}</option>)}
                </select>
              )
              : <SuggestInput id="rename_to" value={to} onChange={setTo} saved={others} same={from} />}
          </div>
          <button type="submit" disabled={busy || !fold(to) || fold(to) === from} className="btn-primary btn-sm">Rename</button>
          <button type="button" onClick={() => { setFrom(''); setTo('') }} className="btn-secondary btn-sm">Cancel</button>
        </form>
      )}
      <GhTable id="field-values" prefsPrefix={PREFS} exportPage={PAGE} rows={values} columns={columns} displayFrom="users"
        rowKey={v => v.value} csvName={`user_field_${field.field_key.toLowerCase()}_values`} maxHeight="30vh"
        emptyText="No user has a value in this field yet" />
    </div>
  )
}
