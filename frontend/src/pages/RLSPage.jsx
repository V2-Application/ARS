import { useEffect, useState, useRef } from 'react'
import { Plus, Trash2, Eye, Search, Shield, Columns, Lock, Unlock, Save, Database, Users, ChevronDown, X, Filter } from 'lucide-react'
import { rlsAPI, usersAPI, tablesAPI } from '@/services/api'
import api from '@/services/api'
import useAuthStore from '@/store/authStore'
import toast from 'react-hot-toast'
import DataScopeTab from '@/components/rls/DataScopeTab'

function SearchSelect({ value, onChange, options, placeholder = 'Search...' }) {
  const [query, setQuery] = useState('')
  const [open, setOpen] = useState(false)
  const ref = useRef()

  useEffect(() => {
    const handler = (e) => { if (ref.current && !ref.current.contains(e.target)) setOpen(false) }
    document.addEventListener('mousedown', handler)
    return () => document.removeEventListener('mousedown', handler)
  }, [])

  const filtered = options.filter(o => o.toLowerCase().includes(query.toLowerCase()))
  const displayValue = value || ''

  const select = (val) => {
    onChange(val)
    setQuery('')
    setOpen(false)
  }

  const clear = (e) => {
    e.stopPropagation()
    onChange('')
    setQuery('')
  }

  return (
    <div ref={ref} className="relative">
      <div
        onClick={() => setOpen(o => !o)}
        className="input flex items-center gap-2 cursor-pointer pr-8"
      >
        {open ? (
          <input
            autoFocus
            value={query}
            onChange={e => setQuery(e.target.value)}
            onClick={e => e.stopPropagation()}
            placeholder={placeholder}
            className="flex-1 bg-transparent outline-none text-sm"
          />
        ) : (
          <span className={`flex-1 text-sm truncate ${displayValue ? 'text-gray-900' : 'text-gray-400'}`}>
            {displayValue || placeholder}
          </span>
        )}
        <div className="absolute right-2 top-1/2 -translate-y-1/2 flex items-center gap-1">
          {displayValue && !open && (
            <button onClick={clear} className="text-gray-400 hover:text-gray-600">
              <X size={12} />
            </button>
          )}
          <ChevronDown size={13} className={`text-gray-400 transition-transform ${open ? 'rotate-180' : ''}`} />
        </div>
      </div>

      {open && (
        <div className="absolute z-50 mt-1 w-full bg-white border border-gray-200 rounded-lg shadow-lg max-h-56 overflow-y-auto">
          {filtered.length === 0 ? (
            <div className="px-3 py-2 text-xs text-gray-400">No tables found</div>
          ) : (
            filtered.map(opt => (
              <button
                key={opt}
                type="button"
                onClick={() => select(opt)}
                className={`w-full text-left px-3 py-1.5 text-xs hover:bg-primary-50 hover:text-primary-700 transition-colors ${
                  opt === value ? 'bg-primary-50 text-primary-700 font-medium' : 'text-gray-700'
                }`}
              >
                {opt}
              </button>
            ))
          )}
        </div>
      )}
    </div>
  )
}

export default function RLSPage() {
  const can = useAuthStore(s => s.can)
  const acc = { create: can('RLS', 'CREATE'), edit: can('RLS', 'EDIT'), del: can('RLS', 'DELETE') }
  const [tab, setTab] = useState('scope') // scope | column
  const [users, setUsers] = useState([])
  const [roles, setRoles] = useState([])

  // Column permissions state
  const [tables, setTables] = useState([])
  const [selTable, setSelTable] = useState('')
  const [selRole, setSelRole] = useState('')
  const [colRestrictions, setColRestrictions] = useState([])
  const [tableColumns, setTableColumns] = useState([])
  const [colLoading, setColLoading] = useState(false)
  const [colSaving, setColSaving] = useState(false)

  useEffect(() => {
    const load = async () => {
      try {
        const [u, r, t] = await Promise.allSettled([
          usersAPI.list({ page_size: 500 }), api.get('/roles'), tablesAPI.listAll(),
        ])
        if (u.status === 'fulfilled') setUsers(u.value.data.data?.users || [])
        if (r.status === 'fulfilled') setRoles(r.value.data.data || [])
        if (t.status === 'fulfilled') setTables(t.value.data.data || [])
      } catch { /* each list falls back to empty */ }
    }
    load()
  }, [])

  // ── Column Permissions ──────────────────────────────────────────────
  const loadColumnPerms = async (table, role) => {
    if (!table || !role) return
    setColLoading(true)
    try {
      const [schemaRes, restrictRes] = await Promise.all([
        tablesAPI.schema(table), rlsAPI.columnRestrictions(table),
      ])
      const cols = schemaRes.data.data?.columns || []
      setTableColumns(cols.map(c => c.column_name || c.name || c))
      const restrictions = restrictRes.data.data || []
      const roleRestrictions = restrictions.filter(r => r.role_id === Number(role))
      setColRestrictions(roleRestrictions)
    } catch { toast.error('Failed to load') }
    finally { setColLoading(false) }
  }

  useEffect(() => { if (selTable && selRole) loadColumnPerms(selTable, selRole) }, [selTable, selRole])

  const getColPerm = (colName) => {
    const r = colRestrictions.find(x => x.column_name === colName)
    return r || { is_visible: true, is_masked: false, can_edit: true, mask_pattern: null }
  }

  const setColPerm = (colName, field, value) => {
    setColRestrictions(prev => {
      const base = prev.find(x => x.column_name === colName)
        || { column_name: colName, role_id: Number(selRole), is_visible: true, is_masked: false, can_edit: true }
      const updated = { ...base, [field]: value }
      if (field === 'is_masked' && value === true) {
        updated.is_visible = false
        updated.can_edit = false
      }
      if ((field === 'is_visible' || field === 'can_edit') && value === true) {
        updated.is_masked = false
      }
      return prev.find(x => x.column_name === colName)
        ? prev.map(x => x.column_name === colName ? updated : x)
        : [...prev, updated]
    })
  }

  const saveColumnPerms = async () => {
    setColSaving(true)
    try {
      const restrictions = tableColumns.map(col => {
        const p = getColPerm(col)
        return { column_name: col, is_visible: p.is_visible, is_masked: p.is_masked, mask_pattern: p.mask_pattern, can_edit: p.can_edit }
      }).filter(r => !r.is_visible || r.is_masked || !r.can_edit) // Only save non-default
      await rlsAPI.bulkColumnRestrictions({ table_name: selTable, role_id: Number(selRole), restrictions })
      toast.success('Column permissions saved')
      loadColumnPerms(selTable, selRole)
    } catch { toast.error('Failed to save') }
    finally { setColSaving(false) }
  }

  const tabStyle = (t) => `px-4 py-2 text-[11px] font-semibold cursor-pointer border-b-2 transition-colors ${
    tab === t ? 'border-primary-600 text-primary-700 bg-primary-50/50' : 'border-transparent text-gray-500 hover:text-gray-700 hover:bg-gray-50'
  }`

  return (
    <div className="space-y-4">
      <div>
        <h1 className="page-title">Row-Level Security</h1>
        <p className="page-subtitle">Limit the stores and products each user or role sees, and which table columns they see or edit</p>
      </div>

      {/* Tabs */}
      <div className="flex border-b border-gray-200">
        <button onClick={() => setTab('scope')} className={tabStyle('scope')}>
          <Filter size={13} className="inline mr-1.5" /> Data scope (store / product)
        </button>
        <button onClick={() => setTab('column')} className={tabStyle('column')}>
          <Columns size={13} className="inline mr-1.5" /> Column Permissions
        </button>
      </div>

      {/* ═══ Data scope Tab ═══ */}
      {tab === 'scope' && <DataScopeTab users={users} roles={roles} acc={acc} />}

      {/* ═══ Column Permissions Tab ═══ */}
      {tab === 'column' && (
        <div className="space-y-4">
          {/* Selectors */}
          <div className="card p-3 flex gap-3 items-end flex-wrap">
            <div className="flex-1 min-w-[200px]">
              <label className="label"><Database size={10} className="inline mr-1" />Table</label>
              <SearchSelect
                value={selTable}
                onChange={setSelTable}
                options={tables.map(t => t.table_name || t)}
                placeholder="Select table..."
              />
            </div>
            <div className="w-[200px]">
              <label className="label"><Shield size={10} className="inline mr-1" />Role</label>
              <select value={selRole} onChange={e => setSelRole(e.target.value)} className="input">
                <option value="">Select role...</option>
                {roles.map(r => <option key={r.id} value={r.id}>{r.role_name} ({r.role_code})</option>)}
              </select>
            </div>
            {selTable && selRole && acc.edit && (
              <button onClick={saveColumnPerms} disabled={colSaving} className="btn-primary">
                {colSaving ? 'Saving...' : <><Save size={12} /> Save Permissions</>}
              </button>
            )}
          </div>

          {/* Column table */}
          {selTable && selRole ? (
            <div className="card overflow-hidden">
              <div className="card-header flex items-center justify-between">
                <span className="text-[11px] font-semibold">{tableColumns.length} columns in {selTable}</span>
                <span className="text-[10px] text-gray-500">
                  Role: {roles.find(r => r.id === Number(selRole))?.role_name || selRole}
                </span>
              </div>
              {colLoading ? (
                <div className="p-8 text-center text-gray-400 text-[11px]">Loading columns...</div>
              ) : (
                <div className="overflow-x-auto">
                  <table className="w-full">
                    <thead>
                      <tr className="bg-gray-50 border-b">
                        <th className="px-3 py-2 text-left">Column</th>
                        <th className="px-3 py-2 text-center w-20">Visible</th>
                        <th className="px-3 py-2 text-center w-20">Can Edit</th>
                        <th className="px-3 py-2 text-center w-20">Masked</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y">
                      {tableColumns.map(col => {
                        const p = getColPerm(col)
                        return (
                          <tr key={col} className={p.is_masked ? 'bg-amber-50 border-amber-100' : 'hover:bg-gray-50'}>
                            <td className="px-3 py-1.5">
                              <div className="flex items-center gap-2">
                                {p.is_masked ? (
                                  <>
                                    <Lock size={11} className="text-amber-500 shrink-0" />
                                    <span className="text-[11px] font-semibold text-amber-600 line-through">{col}</span>
                                    <span className="text-[10px] font-mono tracking-widest text-amber-400">*****</span>
                                  </>
                                ) : (
                                  <code className="text-[11px] font-semibold text-gray-800">{col}</code>
                                )}
                              </div>
                            </td>
                            <td className="px-3 py-1.5 text-center">
                              <input type="checkbox" checked={p.is_visible}
                                onChange={e => setColPerm(col, 'is_visible', e.target.checked)}
                                className="w-3.5 h-3.5 rounded border-gray-300 text-primary-600 cursor-pointer" />
                            </td>
                            <td className="px-3 py-1.5 text-center">
                              <input type="checkbox" checked={p.can_edit}
                                onChange={e => setColPerm(col, 'can_edit', e.target.checked)}
                                className="w-3.5 h-3.5 rounded border-gray-300 text-emerald-600 cursor-pointer" />
                            </td>
                            <td className="px-3 py-1.5 text-center">
                              <input type="checkbox" checked={p.is_masked}
                                onChange={e => setColPerm(col, 'is_masked', e.target.checked)}
                                className="w-3.5 h-3.5 rounded border-gray-300 text-amber-600 cursor-pointer" />
                            </td>
                          </tr>
                        )
                      })}
                    </tbody>
                  </table>
                </div>
              )}
            </div>
          ) : (
            <div className="card p-12 text-center text-gray-400">
              <Lock size={32} className="mx-auto mb-2 opacity-20" />
              <div className="text-[11px]">Select a table and role to manage column permissions</div>
              <div className="text-[9px] text-gray-400 mt-1">
                <b>Visible</b> = column shown to user &nbsp;|&nbsp;
                <b>Can Edit</b> = column editable in data editor &nbsp;|&nbsp;
                <b>Masked</b> = column value hidden (e.g. *****)
              </div>
            </div>
          )}
        </div>
      )}
    </div>
  )
}
