/**
 * Settings › Header names — the directory of every table header of the application (user, 2026-11-30:
 * "double click on header and change name as required and manage internally … in complete application";
 * "build it with shown and default only"; "this feature only admin and superadmin"; "need directory … central all
 * headers related this application … can manage from there also").
 *
 * One row per table × column (ARS_UI_TABLE_COLUMNS, backend services/ui_prefs.py): the page and table, the page's own
 * header (DEFAULT NAME) and the name an admin gave it (SHOWN NAME — every user's header shows it). The column's key
 * stays behind them and is hidden ("i need only default and shown name"). A table joins the directory the first time any browser draws it after this
 * update (LAST SEEN); every header written in the code is listed too, before anyone opens its table (virtual:header-catalog,
 * frontend/scripts/headerCatalog.mjs — user 2026-11-30: "in every where existing and upcoming tables"). TYPE: a report
 * table (GhTable, named on its own) or a page table (any other table: a name applies to that header on every such table
 * of the page — HeaderNamesLayer). Admins only (ADMIN / SUPER_ADMIN): type a name and press Enter (empty = the default), or set /
 * clear the name of every row the filters leave at once. Headers can also be renamed on the table itself: double-click
 * a header, or right-click › Rename header.
 */
import { useEffect, useState, useCallback, useMemo } from 'react'
import { useSearchParams } from 'react-router-dom'
import toast from 'react-hot-toast'
import { RefreshCw, Type, RotateCcw, Pencil } from 'lucide-react'
import { uiPrefsAPI } from '@/services/api'
import { GhTable } from '@/components/reports/GhTable'
import { setColNames } from '@/store/tablePrefs'
import { confirmDialog, promptDialog } from '@/components/ui/ConfirmDialog'
import { fmtDateTime } from '@/utils/istTime'

const KIND = { report: 'Report table', page: 'Page table' }
const kindOf = (tid) => (String(tid).startsWith('page:') ? 'page' : 'report')
const itemOf = (r, name) => ({ table_id: r.table_id, col_key: r.col_key, name, default_label: r.default_label,
                               table_label: r.table_label, page: r.page })

// the SHOWN NAME cell: type and press Enter (or leave the box); Esc puts the saved name back
function NameCell({ r, onSave }) {
  const [v, setV] = useState(r.shown_name || '')
  useEffect(() => { setV(r.shown_name || '') }, [r.shown_name])
  const commit = () => { const t = v.replace(/\s+/g, ' ').trim(); if (t !== (r.shown_name || '')) onSave(r, t) }
  return (
    <span className="inline-flex items-center gap-1 w-full">
      <input value={v} onChange={e => setV(e.target.value)} placeholder={r.default_label || '(no header text)'} maxLength={60}
        aria-label={`Shown name of ${r.default_label || 'the header'} on ${r.table_label || r.table_id}`}
        onKeyDown={e => { if (e.key === 'Enter') { e.preventDefault(); e.currentTarget.blur() } if (e.key === 'Escape') { setV(r.shown_name || ''); e.currentTarget.blur() } }}
        onBlur={commit}
        className={`w-full min-w-[140px] px-1.5 py-0.5 text-xs border rounded focus:outline-none focus:border-indigo-400 ${r.shown_name ? 'border-indigo-300 bg-indigo-50/40 text-indigo-800' : 'border-gray-200'}`} />
      {r.shown_name && (
        <button onClick={() => onSave(r, '')} title="Back to the default name" aria-label={`Default name for ${r.default_label || 'the header'}`}
                className="shrink-0 text-gray-400 hover:text-indigo-700"><RotateCcw size={12} /></button>
      )}
    </span>
  )
}

export default function HeaderDirectory() {
  const [sp] = useSearchParams()
  const [rows, setRows] = useState(null)
  const [q, setQ] = useState(sp.get('q') || '')
  // every header written in the code (read when the app was started / built) — the ones no one has opened yet too
  const [catalog, setCatalog] = useState(null)
  useEffect(() => {
    import('virtual:header-catalog').then(m => setCatalog(m.default || { tables: [] })).catch(() => setCatalog({ tables: [] }))
  }, [])
  const load = useCallback(() => {
    uiPrefsAPI.columns().then(r => setRows(r.data?.data || [])).catch(e => { setRows([]); toast.error(e?.response?.data?.detail || 'Could not read the header directory') })
  }, [])
  useEffect(() => { load() }, [load])
  const save = useCallback(async (items, msg) => {
    try {
      const n = await setColNames(items)
      toast.success(msg || `${n} header name${n === 1 ? '' : 's'} saved`)
      load()
    } catch { /* toast by api */ }
  }, [load])
  const one = useCallback((r, name) => save([itemOf(r, name)], name ? `${r.default_label || 'Header'}: shown as ${name} for every user` : `Back to ${r.default_label || 'its default name'}`), [save])
  // the directory = headers browsers reported + headers in the code no browser reported yet
  const all = useMemo(() => {
    if (!rows) return null
    const have = new Set(rows.map(r => `${r.table_id}\u0001${r.col_key}`))
    const out = rows.map(r => ({ ...r, kind: kindOf(r.table_id) }))
    for (const t of catalog?.tables || []) {
      for (const c of t.columns) {
        const k = `${t.table_id}\u0001${c.key}`
        if (have.has(k)) continue
        have.add(k)
        out.push({ table_id: t.table_id, col_key: c.key, default_label: c.label, table_label: t.label, page: t.page,
                   shown_name: '', updated_by: null, updated_at: null, last_seen: null, kind: t.kind === 'page' ? 'page' : 'report', from_code: true })
      }
    }
    return out
  }, [rows, catalog])
  const nameAll = async (shown) => {
    if (!shown.length) return
    const v = await promptDialog({
      title: `Name ${shown.length} header${shown.length === 1 ? '' : 's'}`,
      subtitle: 'Every row the filters and search leave gets this shown name (e.g. the same column on every page). Leave it empty to put their default names back.',
      input: { label: 'Shown name', optional: true }, confirmLabel: 'Save',
    })
    if (v === null) return
    await save(shown.map(r => itemOf(r, v)))
  }
  const resetAll = async (shown) => {
    const named = shown.filter(r => r.shown_name)
    if (!named.length) return
    if (!await confirmDialog({ tone: 'warn', title: `Put back the default name of ${named.length} header${named.length === 1 ? '' : 's'}?`,
      body: 'Every user sees the page\'s own header names again on those columns.', confirmLabel: 'Default names' })) return
    await save(named.map(r => itemOf(r, '')))
  }
  const stats = useMemo(() => ({
    tables: new Set((all || []).map(r => r.table_id)).size,
    named: (all || []).filter(r => r.shown_name).length,
    unseen: (all || []).filter(r => r.from_code).length,
  }), [all])
  const columns = [
    { key: 'page', label: 'PAGE', render: r => (r.page ? <a href={r.page} className="text-indigo-600 hover:underline">{r.page}</a> : '') },
    { key: 'table_id', label: 'TABLE', tip: 'The table\'s id (the same as its saved layout); hover shows its export name',
      render: r => <span title={r.table_label || ''}>{r.table_id}</span> },
    { key: 'kind', label: 'TYPE', value: r => KIND[r.kind] || '',
      tip: 'Report table: its headers are named on that table only. Page table: any other table of the page (no id of its own) — a name applies to that header on every such table of the page' },
    // the column's internal name (its key; a plain table's = its header text, AG Grid's = its col-id) — hidden for a while,
    // shown again (user 2026-11-30: "changed name show me everywhere as hover or tooltips as applied and add internal also")
    { key: 'col_key', label: 'INTERNAL NAME', cls: 'font-mono text-gray-600', tip: 'The column in the code and the data — it never changes; filters, sort, views and exports keep using it' },
    { key: 'default_label', label: 'DEFAULT NAME', tip: 'The header the page draws (as last seen)' },
    { key: 'shown_name', label: 'SHOWN NAME', nofilter: false, tip: 'What every user\'s header shows. Type and press Enter; empty = the default name',
      render: r => <NameCell r={r} onSave={one} /> },
    { key: 'updated_by', label: 'SET BY' },
    { key: 'updated_at', label: 'WHEN (IST)', value: r => (r.updated_at ? fmtDateTime(r.updated_at, { seconds: false }) : '') },
    { key: 'last_seen', label: 'LAST SEEN (IST)', value: r => (r.last_seen ? fmtDateTime(r.last_seen, { seconds: false }) : r.from_code ? 'not opened yet' : ''),
      tip: 'The last time a browser drew the table. "not opened yet" = found in the code; no one has opened it since this update' },
  ]
  return (
    <div className="space-y-3">
      <div className="flex items-start gap-2 text-sm text-gray-600">
        <Type size={16} className="mt-0.5 text-indigo-600" />
        <div>
          Every table header of the application, in one place — every table in the code and every table people open, report tables and all
          other tables. <b>Shown name</b> is what every user sees; leave it empty and the page&apos;s own <b>default name</b> shows. The
          <b>internal name</b> never changes, so filters, sort, saved views, exports and uploads keep working; hovering a renamed header
          on any page shows all three. You can also rename on any table itself:
          <b>double-click a header</b>, or right-click it › Rename header. Admins only (ADMIN / SUPER_ADMIN). A new table is listed by itself.
        </div>
        <div className="flex-1" />
        <button onClick={load} className="flex items-center gap-1 px-2 py-1 text-xs border rounded hover:bg-gray-50"><RefreshCw size={12} /> Refresh</button>
      </div>
      <GhTable id="header-directory" prefsPrefix="settings.table." rows={all || []} columns={columns}
        rowKey={r => `${r.table_id}|${r.col_key}`} search={q} onSearch={setQ}
        emptyText={all ? 'No table found' : 'Loading…'} maxHeight="calc(100vh - 300px)"
        toolbar={(shown) => (
          <span className="inline-flex flex-wrap items-center gap-2 text-xs">
            <span className="text-gray-500">{stats.tables} tables · {(all || []).length} headers · {stats.named} renamed{stats.unseen ? ` · ${stats.unseen} not opened yet` : ''}</span>
            <button onClick={() => nameAll(shown)} disabled={!shown.length} className="inline-flex items-center gap-1 px-2 py-1 border border-indigo-300 text-indigo-700 rounded hover:bg-indigo-50 disabled:opacity-40">
              <Pencil size={12} /> Name the {shown.length} shown…
            </button>
            <button onClick={() => resetAll(shown)} disabled={!shown.some(r => r.shown_name)} className="inline-flex items-center gap-1 px-2 py-1 border border-gray-300 rounded hover:bg-gray-50 disabled:opacity-40">
              <RotateCcw size={12} /> Default names for the shown
            </button>
          </span>
        )} />
    </div>
  )
}
