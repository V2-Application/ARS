/**
 * Settings › Table display & defaults (admin only — role ADMIN / SUPER_ADMIN; backend endpoints/ui_prefs.py).
 *
 * 1. Display for all tables (user, 2026-11-24: "implement in global setting also"): the same choices as
 *    any table's Display panel (DISPLAY_CHOICES in GhTable), set once for every table —
 *      • Everyone (default): saved as the admin default of the all-tables Display (table id '*'); every
 *        user without their own all-tables choice sees it. Changes wait for Save.
 *      • Only me: the admin's own all-tables Display (saved for the login at once, like the panel).
 *    A preview table shows the look in use now.
 * 2. Every default view an admin set: the table, what it holds, who set it and when (IST), how many users
 *    keep their own view of it, and Clear (users without their own view go back to the built-in look).
 *    A table's default is set on the table itself: change it, then "Everyone (default view)" in the blue
 *    bar, or "Save for everyone" next to "Your view".
 */
import { useEffect, useState, useCallback } from 'react'
import toast from 'react-hot-toast'
import { RefreshCw, Users, SlidersHorizontal } from 'lucide-react'
import { uiPrefsAPI } from '@/services/api'
import { GhTable, DISPLAY_CHOICES, DISPLAY_DEFAULT } from '@/components/reports/GhTable'
import { useTablePrefs, setAllTablesDisplay, saveDefault, clearDefault, deleteView, ALL_TABLES } from '@/store/tablePrefs'
import { confirmDialog } from '@/components/ui/ConfirmDialog'
import { fmtDateTime } from '@/utils/istTime'

// what a table shows when nothing is chosen (a plain report table: full figures, one-line headers, 1 frozen column)
const BUILT_IN = { ...DISPLAY_DEFAULT, numbers: 'full', headers: 'line', freeze: 1 }
const label = (k, v) => (DISPLAY_CHOICES.find(c => c[1] === k)?.[2] || []).find(([x]) => String(x) === String(v))?.[1] ?? String(v)

const PREVIEW_ROWS = [
  { st: 'U124', name: 'MATHURA', mj: 'M_W_SHIRT_FS', note: 'A long remark: one line cut with … (full text on hover), or wrapped when Long text is Wrap', mbq: 76749, stk: 1323323, ex: 13968, fr: 87.5 },
  { st: 'HX54', name: 'LATUR', mj: 'L_KURTI_ST', note: 'Short note', mbq: 92310, stk: 89640, ex: 18550, fr: 97.1 },
  { st: 'HF05', name: 'KOYILANDY', mj: 'IBW_B_SUIT', note: '', mbq: 1475, stk: 847, ex: 0, fr: 57.4 },
  { st: 'HQ02', name: 'GANGTOK', mj: 'MW_SWTR_FS', note: 'Winter option', mbq: 38250, stk: 39410, ex: 9409, fr: 103 },
]
const PREVIEW_COLS = [
  { key: 'st', label: 'ST_CD' }, { key: 'name', label: 'STORE NAME' }, { key: 'mj', label: 'MAJ_CAT' },
  { key: 'note', label: 'NOTE (LONG TEXT)' },
  { key: 'mbq', label: 'MBQ', align: 'right' }, { key: 'stk', label: 'STOCK', align: 'right' },
  // a figure the page draws itself (bold, written "13,968") follows Numbers too
  { key: 'ex', label: 'EXCESS (PAGE-DRAWN)', align: 'right', render: r => <b className="text-amber-700">{r.ex.toLocaleString('en-IN')}</b> },
  { key: 'fr', label: 'FR %', align: 'right', render: r => `${r.fr}%` },
]

function DisplayAllTables({ admin, usersOwn, onSaved }) {
  const st = useTablePrefs()
  const def = st.defaults?.[ALL_TABLES]?.prefs || {}
  const mine = st.mine?.[ALL_TABLES] || {}
  const [who, setWho] = useState('everyone')       // 'everyone' = the admin default | 'me' = this login
  const [draft, setDraft] = useState({})           // Everyone: changes not saved yet
  const [busy, setBusy] = useState(false)
  const shown = who === 'everyone' ? { ...BUILT_IN, ...def, ...draft } : { ...BUILT_IN, ...def, ...mine }
  const dirty = Object.keys(draft).some(k => String(draft[k]) !== String(def[k] ?? BUILT_IN[k]))
  const pick = (k, v) => (who === 'everyone' ? setDraft(d => ({ ...d, [k]: v })) : setAllTablesDisplay({ [k]: v }))
  const saveEveryone = async () => {
    const next = Object.fromEntries(Object.entries({ ...def, ...draft }).filter(([k, v]) => v != null && String(v) !== String(BUILT_IN[k])))
    if (!await confirmDialog({ title: 'Make this every user\'s Display?',
      body: `Every table of every user who has not chosen their own all-tables Display will show: ${Object.entries(next).map(([k, v]) => `${DISPLAY_CHOICES.find(c => c[1] === k)?.[0] || k} ${label(k, v)}`).join(' · ') || 'the built-in look'}.`
        + (usersOwn ? ` ${usersOwn} user(s) keep their own choice until they press Back to default.` : ''),
      confirmLabel: 'Save for everyone' })) return
    setBusy(true)
    try {
      if (Object.keys(next).length) await saveDefault(ALL_TABLES, next, { label: 'All tables' })
      else await clearDefault(ALL_TABLES)
      setDraft({}); toast.success('Display saved for everyone'); onSaved?.()
    } catch (e) { toast.error(e?.response?.data?.detail || 'Not saved') } finally { setBusy(false) }
  }
  const clearEveryone = async () => {
    if (!await confirmDialog({ tone: 'danger', title: 'Clear the everyone Display?',
      body: 'Users without their own all-tables choice go back to the built-in look.', confirmLabel: 'Clear' })) return
    setBusy(true)
    try { await clearDefault(ALL_TABLES); setDraft({}); toast.success('Everyone Display cleared'); onSaved?.() }
    catch (e) { toast.error(e?.response?.data?.detail || 'Not cleared') } finally { setBusy(false) }
  }
  const btn = (on) => `px-2 py-0.5 border-l first:border-l-0 border-gray-300 ${on ? 'bg-indigo-50 text-indigo-700 font-semibold' : 'hover:bg-gray-50 text-gray-600'}`
  return (
    <div className="border border-gray-200 rounded-lg p-3 space-y-3">
      <div className="flex flex-wrap items-center gap-2">
        <SlidersHorizontal size={16} className="text-indigo-600" />
        <span className="font-semibold text-gray-800">Display for all tables</span>
        <span className="text-xs text-gray-500">— the same choices as a table's Display button; set once here and every report follows.</span>
      </div>
      <div className="flex flex-wrap items-center gap-2 text-xs">
        <span className="w-[86px] text-gray-500">Set it for</span>
        <span className="inline-flex border border-gray-300 rounded overflow-hidden">
          {[['everyone', 'Everyone (default)'], ['me', 'Only me']].map(([v, t]) => (
            <button key={v} onClick={() => setWho(v)} disabled={v === 'everyone' && !admin} aria-pressed={who === v}
              className={`px-2 py-0.5 border-l first:border-l-0 border-gray-300 ${who === v ? 'bg-indigo-600 text-white font-semibold' : 'hover:bg-gray-50 text-gray-600'}`}>{t}</button>
          ))}
        </span>
        <span className="text-gray-400">
          {who === 'everyone'
            ? `Every user who has not chosen their own sees this${usersOwn ? ` (${usersOwn} user(s) have their own)` : ''}. Changes wait for Save.`
            : 'Your login only, saved at once — over the everyone Display.'}
        </span>
      </div>
      <div className="grid gap-1.5 text-xs" style={{ gridTemplateColumns: 'repeat(auto-fill, minmax(360px, 1fr))' }}>
        {DISPLAY_CHOICES.map(([lab, k, items]) => (
          <div key={k} className="flex items-center gap-2">
            <span className="w-[86px] shrink-0 text-gray-500">{lab}</span>
            <span className="inline-flex flex-wrap border border-gray-300 rounded overflow-hidden">
              {items.map(([v, t]) => (
                <button key={String(v)} onClick={() => pick(k, v)} aria-pressed={String(shown[k]) === String(v)} className={btn(String(shown[k]) === String(v))}>{t}</button>
              ))}
            </span>
            {who === 'me' && mine[k] != null && <span className="text-[10px] text-amber-700">yours</span>}
            {who === 'everyone' && draft[k] != null && String(draft[k]) !== String(def[k] ?? BUILT_IN[k]) && <span className="text-[10px] text-amber-700">not saved</span>}
          </div>
        ))}
      </div>
      <div className="flex flex-wrap items-center gap-2 text-xs">
        {who === 'everyone' ? (<>
          <button onClick={saveEveryone} disabled={busy || !dirty}
            className="px-3 py-1 rounded bg-indigo-600 text-white font-semibold disabled:opacity-40">Save for everyone</button>
          {dirty && <button onClick={() => setDraft({})} className="text-gray-500 hover:underline">Undo changes</button>}
          {Object.keys(def).length > 0 && <button onClick={clearEveryone} disabled={busy} className="text-rose-600 hover:underline">Clear the everyone Display</button>}
          <span className="text-gray-400">{Object.keys(def).length
            ? `Everyone now: ${Object.entries(def).map(([k, v]) => `${DISPLAY_CHOICES.find(c => c[1] === k)?.[0] || k} ${label(k, v)}`).join(' · ')}`
            : 'No everyone Display yet — tables show the built-in look.'}</span>
        </>) : (<>
          {Object.keys(mine).length > 0 && <button onClick={() => setAllTablesDisplay(null)} className="text-gray-600 hover:underline">Back to the everyone Display</button>}
          <span className="text-gray-400">{Object.keys(mine).length ? `Yours: ${Object.entries(mine).map(([k, v]) => `${DISPLAY_CHOICES.find(c => c[1] === k)?.[0] || k} ${label(k, v)}`).join(' · ')}` : 'You follow the everyone Display.'}</span>
        </>)}
      </div>
      <div>
        <div className="text-xs text-gray-500 mb-1">Preview — your look now (yours over the everyone Display{who === 'everyone' && dirty ? '; unsaved everyone changes show after Save' : ''}):</div>
        <GhTable id="settings-display-preview" prefsPrefix="settings.table." rows={PREVIEW_ROWS} columns={PREVIEW_COLS} rowKey={r => r.st}
          maxHeight="220px" emptyText="—"
          totals={shownRows => ({ st: `Total (${shownRows.length})`, mbq: shownRows.reduce((a, r) => a + r.mbq, 0),
                                  stk: shownRows.reduce((a, r) => a + r.stk, 0), ex: shownRows.reduce((a, r) => a + r.ex, 0) })} />
      </div>
    </div>
  )
}

export default function TableDefaults() {
  const [rows, setRows] = useState(null)
  const st = useTablePrefs()
  const load = useCallback(() => {
    uiPrefsAPI.defaults().then(r => setRows(r.data?.data || [])).catch(e => { setRows([]); toast.error(e?.response?.data?.detail || 'Could not read the defaults') })
  }, [])
  useEffect(() => { load() }, [load])
  const clear = async (r) => {
    if (!await confirmDialog({ tone: 'danger', title: `Clear the default of "${r.label}"?`,
      body: 'Users without their own view go back to the built-in look.', confirmLabel: 'Clear' })) return
    try { await clearDefault(r.table_id); toast.success('Default cleared'); load() } catch (e) { toast.error(e?.response?.data?.detail || 'Not cleared') }
  }
  const columns = [
    { key: 'label', label: 'TABLE', tip: 'The table (its CSV name); All tables = Display for every table' },
    { key: 'page', label: 'PAGE', render: r => (r.page ? <a href={r.page} className="text-indigo-600 hover:underline">{r.page}</a> : '') },
    { key: 'what', label: 'DEFAULT', wrap: true, tip: 'What the default sets' },
    { key: 'updated_by', label: 'SET BY' },
    { key: 'updated_at', label: 'WHEN (IST)', value: r => fmtDateTime(r.updated_at, { seconds: false }) },
    { key: 'users_own', label: 'USERS WITH OWN VIEW', align: 'right', tip: 'Users who changed this table for themselves — they keep their view until they press Back to default' },
    { key: 'act', label: '', nofilter: true, noexport: true, render: r => <button onClick={() => clear(r)} className="text-rose-600 hover:underline text-xs">Clear</button> },
  ]
  const allRow = (rows || []).find(r => r.table_id === ALL_TABLES)
  // named views an admin published for everyone (every user picks them from the table's Views ▾)
  const shared = Object.entries(st.shared || {}).flatMap(([tid, vs]) => Object.entries(vs || {}).map(([name, v]) => ({
    key: `${tid}|${name}`, tid, name, label: v.label || tid, page: v.page || '', by: v.by || '', at: v.at || '',
    what: `${(v.prefs?.hidden || []).length} hidden${v.prefs?.sort?.key ? `, sorted by ${v.prefs.sort.key}` : ''}${v.prefs?.display && Object.keys(v.prefs.display).length ? `, own Display (${Object.keys(v.prefs.display).join(', ')})` : ''}`,
  })))
  const unpublish = async (r) => {
    if (!await confirmDialog({ tone: 'danger', title: `Delete the view "${r.name}" for everyone?`,
      body: `Table: ${r.label}. Users who have it on their table keep that layout as their own view.`, confirmLabel: 'Delete view' })) return
    try { await deleteView(r.tid, r.name, { shared: true }); toast.success('View deleted') } catch (e) { toast.error(e?.response?.data?.detail || 'Not deleted') }
  }
  const viewCols = [
    { key: 'name', label: 'VIEW', tip: 'The name users pick from the table’s Views ▾' },
    { key: 'label', label: 'TABLE' },
    { key: 'page', label: 'PAGE', render: r => (r.page ? <a href={r.page} className="text-indigo-600 hover:underline">{r.page}</a> : '') },
    { key: 'what', label: 'KEEPS', wrap: true },
    { key: 'by', label: 'SET BY' },
    { key: 'at', label: 'WHEN (IST)', value: r => fmtDateTime(r.at, { seconds: false }) },
    { key: 'act', label: '', nofilter: true, noexport: true, render: r => <button onClick={() => unpublish(r)} className="text-rose-600 hover:underline text-xs">Delete</button> },
  ]
  return (
    <div className="space-y-4">
      <DisplayAllTables admin={!!st.admin} usersOwn={allRow?.users_own || 0} onSaved={load} />
      <div className="space-y-3">
        <div className="flex items-start gap-2 text-sm text-gray-600">
          <Users size={16} className="mt-0.5 text-indigo-600" />
          <div>
            Default views every user sees until they set their own. To set one, open the table, change it (Display, Columns, widths, groups),
            then choose <b>Everyone (default view)</b> in the blue bar — or <b>Save for everyone</b> next to <i>Your view</i>.
            Only admins (ADMIN / SUPER_ADMIN) can set or clear a default.
          </div>
          <div className="flex-1" />
          <button onClick={load} className="flex items-center gap-1 px-2 py-1 text-xs border rounded hover:bg-gray-50"><RefreshCw size={12} /> Refresh</button>
        </div>
        <GhTable id="table-defaults" prefsPrefix="settings.table."
          rows={rows || []} columns={columns} rowKey={r => r.table_id} emptyText={rows ? 'No default set yet — every table shows its built-in look' : 'Loading…'} />
      </div>
      <div className="space-y-3">
        <div className="flex items-start gap-2 text-sm text-gray-600">
          <Users size={16} className="mt-0.5 text-indigo-600" />
          <div>
            Named views for everyone: layouts an admin published under a name — every user can pick them from the table&apos;s <b>Views ▾</b>
            (users also keep views of their own there). To publish one, open the table, set it up, then <b>Views ▾ › Publish the layout as a view for everyone</b>.
          </div>
        </div>
        <GhTable id="table-shared-views" prefsPrefix="settings.table."
          rows={shared} columns={viewCols} rowKey={r => r.key} emptyText="No view published for everyone yet" />
      </div>
    </div>
  )
}
