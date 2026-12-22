/**
 * The shared ARS table (Reports › Grid Hierarchy, Grid Stock Validation, Size Swap and
 * their detail windows), built to docs/obsidian/Table Standard.md:
 * search (waits for a typing pause), column filters that cascade (a filter lists only the
 * values left by the other filters and the search, each with its row count), (keep / exclude values, min–max on
 * figures, blank / not blank) shown as chips, natural sort with blanks last, show / hide /
 * move / find columns, column groups (bands) moved as a whole — drag the group header or its
 * ‹ › — with columns moved inside their group, resize + Autofit, frozen columns, TOTAL row, Display (rows, text,
 * numbers, headers, long text, freeze, zebra, lines, height), full screen, Export ▾ (CSV
 * of the shown or all rows, dated file name, only with the page's Export right), Reset
 * layout, Esc closes the top layer. Plus the KPI tile and helpers.
 * Speed: more than WIN_MIN rows → only the rows in view are drawn (+ OVERSCAN), so 12k rows
 * scroll and redraw like 60; the TOTAL row is worked out once per set of rows; filters check
 * only the columns that have one. Widths: every column fits its content when the data loads
 * (the longest value of each column counts, not only the rows in view); the user's own
 * dragged widths win; Autofit / double-click an edge fit again.
 * Kept in this browser, per table (prefsPrefix + id): widths, hidden, order, group order, sort, its own
 * filters / search and its Display. A table with no Display of its own starts from the
 * table it was opened from (a GhTable around it, or displayFrom = that table's id), so a
 * detail window looks like its parent. Figures a page draws itself follow Display ›
 * Numbers when drawn with <Fig> / <Num> (they read the table they sit in).
 * Server mode (Table Standard 10.1, 2026-11-20 — Pending Trend rows: "filter and sort can work
 * with all data"): with `server` = { total, valuesOf(key) } the page's server filters, searches
 * and sorts every row and sends the first part; the table then shows `rows` as they come (no
 * filter / sort of its own), counts against `total`, and a column's filter lists the server's
 * values (`valuesOf` → { values, counts, note }). The page holds the state: `filters` /
 * `onFilters`, `search` / `onSearch`, `sortState` / `onSortState`, and asks its server on change.
 */
import { useState, useEffect, useLayoutEffect, useMemo, useCallback, useRef, createContext, useContext, cloneElement, isValidElement } from 'react'
import {
  Search, X, Filter, ChevronUp, ChevronDown, Columns3, ArrowUp, ArrowDown, Maximize2, Minimize2, Download,
  SlidersHorizontal, RotateCcw, Expand, MoreHorizontal, MoveHorizontal, Pencil, Ungroup, Users, User,
  Bookmark, Trash2, Check, Save, BookOpen,
} from 'lucide-react'
import toast from 'react-hot-toast'
import { TipLayer, tipRows, nameRows } from '@/components/reports/HoverTable'   // header tips as a table (Table Standard 7.3)
import { ssnSpotOf, withSsnColumn, askSsnForRows, useSsnVersion } from '@/components/reports/articleSsn'   // SSN on report tables (3.10)
import useAuthStore from '@/store/authStore'
import { useTablePrefs, tablePrefs, layoutFor, allTablesDisplay, setAllTablesDisplay, saveMine, clearMine, saveDefault, ALL_TABLES,
  viewsOf, saveView, deleteView, setColNames, reportColumns } from '@/store/tablePrefs'
import { confirmDialog, promptDialog } from '@/components/ui/ConfirmDialog'
import ColumnFilterPopover, { passColumn, filterActive, matchGlobal, exportCsv, cascadeValues, rangeText } from '@/components/facons/ColumnFilter'

const GH_PAGE = 'PAGE_GRID_HIERARCHY_REPORT'
const NO_NAMES = {}
// the Display of the table a cell (or a detail window opened from it) sits in
const GhCtx = createContext(null)
// Module full screen (Table Standard 1.6, user 2026-11-27: "i want to all tables based on module and that module
// open in full screen"): a page wraps a table and what opens from it (its drill, a row's detail …) in a module
// and gives { full, toggle(el) } here — every GhTable inside then takes the whole module full screen with its
// Full screen button (the module, not the table alone, so a drill opened from a row shows too). Esc is the page's.
export const GhFullHost = createContext(null)

// a layout as a named view keeps it (no view name of its own); compared key-sorted, so a view and the table
// match whatever order the keys came back from the server in
const layoutOnly = (l) => { const { view, ...rest } = l || {}; return rest }   // eslint-disable-line no-unused-vars
const canon = (v) => (Array.isArray(v) ? v.map(canon) : v && typeof v === 'object'
  ? Object.fromEntries(Object.keys(v).sort().filter(k => v[k] != null).map(k => [k, canon(v[k])])) : v)
const sameLayout = (a, b) => JSON.stringify(canon(layoutOnly(a))) === JSON.stringify(canon(layoutOnly(b)))
const coll = new Intl.Collator(undefined, { numeric: true, sensitivity: 'base' })
const isBlank = (x) => x == null || x === ''
const stamp = () => {
  const d = new Date(), p = (n) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}_${p(d.getHours())}${p(d.getMinutes())}`
}

export const fmt = (v) => (v == null || v === '' ? '' : typeof v === 'number' ? Math.round(v).toLocaleString('en-IN') : String(v))

// a figure in thousands from 1,000 up — 1.2k, 29.5k, 221k, 3,912k; below 1,000 as fmt
export const fk = (v) => {
  if (v == null || v === '') return ''
  const n = typeof v === 'number' ? v : Number(v)
  if (!Number.isFinite(n)) return String(v)
  if (Math.abs(n) < 1000) return fmt(n)
  const k = n / 1000
  return Math.abs(k) < 100
    ? `${(Math.round(k * 10) / 10).toLocaleString('en-IN', { maximumFractionDigits: 1 })}k`
    : `${Math.round(k).toLocaleString('en-IN')}k`
}

// lakhs / crores from 1,00,000 up — 3.9 L, 2.45 Cr; below as fmt
export const fl = (v) => {
  const n = typeof v === 'number' ? v : Number(v)
  if (v == null || v === '' || !Number.isFinite(n)) return fmt(v)
  const a = Math.abs(n)
  if (a >= 1e7) return `${(n / 1e7).toLocaleString('en-IN', { maximumFractionDigits: 2 })} Cr`
  if (a >= 1e5) return `${(n / 1e5).toLocaleString('en-IN', { maximumFractionDigits: 1 })} L`
  return fmt(n)
}

// Auto: the unit that reads best for the size, Indian style — below 1,000 as is, then k (up to
// 99.9k), L (lakhs, up to 99.9 L), Cr (crores): 845 · 12.3k · 7.53 L · 2.97 Cr (2026-11-18: "7,529k"
// in k mode is hard to read)
export const fa = (v) => {
  const n = typeof v === 'number' ? v : Number(v)
  if (v == null || v === '' || !Number.isFinite(n)) return fmt(v)
  const a = Math.abs(n)
  if (a < 1000) return fmt(n)
  if (a < 1e5) return `${(n / 1e3).toLocaleString('en-IN', { maximumFractionDigits: a < 1e4 ? 1 : 0 })}k`
  if (a < 1e7) return `${(n / 1e5).toLocaleString('en-IN', { maximumFractionDigits: 2 })} L`
  return `${(n / 1e7).toLocaleString('en-IN', { maximumFractionDigits: 2 })} Cr`
}
// a figure in a number format: full · k · lcr (L / Cr from 1 lakh) · auto (k / L / Cr)
export const fnum = (n, m) => (m === 'k' ? fk(n) : m === 'lcr' ? fl(n) : m === 'auto' ? fa(n) : fmt(n))

// a figure in the number format of the table it sits in (Display › Numbers), the exact
// figure on hover when shortened; outside a table: mode, else full
// dp: decimals kept in full (BGT GND 692.81); k / L·Cr / Auto shorten as usual
export function Fig({ v, className, mode, dp }) {
  const ctx = useContext(GhCtx)
  const m = ctx?.numbers || mode || globalDisplay().numbers || 'full'
  const n = typeof v === 'number' ? v : Number(v)
  if (isBlank(v) || !Number.isFinite(n)) return className ? <span className={className}>{fmt(v)}</span> : fmt(v)
  const exact = dp ? n.toLocaleString('en-IN', { maximumFractionDigits: dp }) : fmt(n)
  const s = m === 'full' ? exact : fnum(n, m)
  return <span className={className} title={s !== exact ? exact : undefined}>{s}</span>
}

// Figures a page draws itself in a figure column (a column's render writing "13,968" or a number, often
// inside <b> / <span> / a hover) follow Display › Numbers too (user, 2026-11-24 "Display feature not
// working": those cells stayed full while the rest showed 1.2k / L): plain figures from 1,000 up become
// <Fig>; anything else (%, words, dates, small or decimal figures) stays as the page wrote it.
const FIG_TEXT = /^-?(\d{1,3}(,\d{2,3})+|\d+)(\.\d+)?$/
export function figify(node) {
  if (typeof node === 'number' || typeof node === 'string') {
    const t = typeof node === 'string' ? node.trim() : null
    const n = t === null ? node : (FIG_TEXT.test(t) ? Number(t.replace(/,/g, '')) : NaN)
    return Number.isFinite(n) && Math.abs(n) >= 1000 ? <Fig v={n} /> : node
  }
  if (Array.isArray(node)) {
    let changed = false
    const out = node.map((x, i) => {
      const y = figify(x)
      if (y === x) return x
      changed = true
      return isValidElement(y) && y.key == null ? cloneElement(y, { key: `f${i}` }) : y
    })
    return changed ? out : node
  }
  if (isValidElement(node) && node.type !== Fig && node.props && node.props.children != null) {
    const kids = figify(node.props.children)
    return kids === node.props.children ? node : cloneElement(node, undefined, kids)
  }
  return node
}

// a figure in k outside a table (KPI tiles, cards); inside a table it follows Display › Numbers
export function Num({ v, className }) {
  return <Fig v={v} className={className} mode="k" />
}

export const saveBlob = (res, fallback) => {
  const cd = res.headers?.['content-disposition'] || ''
  const m = /filename=([^;]+)/.exec(cd)
  const url = URL.createObjectURL(res.data)
  const a = document.createElement('a')
  a.href = url; a.download = m ? m[1].replace(/"/g, '') : fallback; a.click()
  URL.revokeObjectURL(url)
}

const readPrefs = (key) => {
  try { return JSON.parse(localStorage.getItem(key) || 'null') || {} } catch { return {} }
}
const writePrefs = (key, p) => {
  try { localStorage.setItem(key, JSON.stringify(p)) } catch { /* private window */ }
}

// ── Display for ALL tables (user, 2026-11-19: "this should be global, so that I can change once and
// implement everywhere"): one set of choices every table follows — the admin's default with the user's
// own choices over it, kept on the server per user (store/tablePrefs.js, table id '*'). A table keeps
// its own choice only for what was set with "This table only".
export const globalDisplay = () => allTablesDisplay()
export function setGlobalDisplay(patch) { setAllTablesDisplay(patch) }
/** The all-tables Display; a component calling it redraws when it changes. */
export function useGlobalDisplay() {
  const st = useTablePrefs()
  return useMemo(() => allTablesDisplay(), [st])   // eslint-disable-line react-hooks/exhaustive-deps
}

// a filter as a chip: "2 values", "not DH24", "≥ 1", "blank"
const fSummary = (f) => {
  const p = []
  if (f.sel?.length) p.push(`${f.mode === 'out' ? 'not ' : ''}${f.sel.length === 1 ? (f.sel[0] || '(blank)') : `${f.sel.length} values`}`)
  else if (f.q?.trim()) p.push(`${f.mode === 'out' ? 'not ' : ''}"${f.q.trim()}"`)
  const range = rangeText(f)   // "< 50", "≥ 10", "> 0", "10 – 50", "> 10 and ≤ 50"
  if (range) p.push(range)
  if (f.blank === 'blank') p.push('blank')
  if (f.blank === 'notblank') p.push('not blank')
  return p.join(', ')
}

// ── Display: per table ────────────────────────────────────────────────────
// null = the table's own default (numbers: k when the page asks for compact;
// headers: wrap when the page asks for wrapHeader; freeze: 1 when stickyFirst)
// Autofit never makes a column wider than this (a long remark ends in … with the full text on hover)
const FIT_MAX = 480
const FIT_WRAP_MAX = 320     // a long-text column that wraps (its own wrap, or Display › Long text: wrap) fits up to this
const FIT_MIN = 28           // the narrowest a fitted column gets (padding + a figure or two)
// wrapped headers: Autofit sizes a column by its cell values, not its header (user, 2026-11-10); a header
// keeps only this much of its longest word on a line (≈ 4–5 capitals), a longer word breaks over lines
// (REQUIREMENT over a 5-digit column → REQU / IREM / ENT) so more columns fit on the screen
const HEAD_WORD_MAX = 30
let _measureCtx = null
const textWidth = (text, font) => {
  try {
    _measureCtx = _measureCtx || document.createElement('canvas').getContext('2d')
    _measureCtx.font = font
    return _measureCtx.measureText(text).width
  } catch { return 0 }
}
// more rows than WIN_MIN → only the rows in view are drawn, OVERSCAN more above and below;
// the rest are spacers, so 12k rows scroll and redraw like 60
const WIN_MIN = 150
const OVERSCAN = 20
const PREFS_V = 2            // v2: widths are the user's own only (v1 also kept Autofit's, with a 58 px header floor)
const DISPLAY_V = 2          // dv2 (2026-11-19): Display is for all tables; a table's own choices from before are dropped
export const DISPLAY_DEFAULT = { rows: 'compact', text: 'M', numbers: null, headers: null, longText: 'line', freeze: null, zebra: false, lines: 'rows', height: 'fixed', width: 'content' }
// Fit to screen (Display › Width, or the toolbar button): the table goes compact — tight padding,
// wrapped headers (text keeps Display › Text, figures Display › Numbers) — its columns are measured on that,
// then they share the box's width: stretched to fill it when they fit; when they do not, text columns
// give room (cut text ends in …, full text on hover) while figures keep their width — a table still
// wider keeps its sideways scroll (66 columns cannot be read on one screen — hide some in Columns).
const FIT_SCREEN_MIN = 30
const FIT_TEXT_MIN = 0.5     // a text column squeezes to half its width at most; figures never squeeze
const FIT_TEXT_KEEP = 100    // text up to this wide (codes, dates, RDC, status) is never squeezed, nor squeezed below it
// what a detail window takes over from its parent table (not freeze / height: other columns, other box)
const INHERITED = ['rows', 'text', 'numbers', 'headers', 'longText', 'zebra', 'lines']
// the app's stylesheet sets main td / th sizes with !important, so these do too (M = the app's own look)
// [&_*]: a chip, note or link a page draws inside the cell takes the same size (Display › Text everywhere)
// 2 px steps so S / M / L are seen (2026-11-19: S was 10 px next to M 11 px — no visible change)
const TD_TEXT = { S: '!text-[9px] [&_*]:![font-size:inherit]', M: '!text-[11px] [&_*]:![font-size:inherit]', L: '!text-[13px] [&_*]:![font-size:inherit]' }
const TH_TEXT = { S: '!text-[7.5px]', M: '!text-[9px]', L: '!text-[11px]' }

// The Display choices (one list): each table's Display panel and Settings › Table defaults › Display
// for all tables use it — [label, key, [[value, text], …]]
export const DISPLAY_CHOICES = [
  ['Rows', 'rows', [['compact', 'Compact'], ['normal', 'Normal'], ['comfortable', 'Comfortable']]],
  ['Text', 'text', [['S', 'S'], ['M', 'M'], ['L', 'L']]],
  ['Numbers', 'numbers', [['full', '12,34,567'], ['k', '1.2k'], ['lcr', 'L / Cr'], ['auto', 'Auto k·L·Cr']]],
  ['Width', 'width', [['content', 'Fit content'], ['fit', 'Fit to screen']]],
  ['Headers', 'headers', [['line', 'One line'], ['wrap', 'Wrap']]],
  ['Long text', 'longText', [['line', 'One line …'], ['wrap', 'Wrap']]],
  ['Freeze', 'freeze', [[0, 'None'], [1, '1'], [2, '2'], [3, '3']]],
  ['Zebra', 'zebra', [[false, 'Off'], [true, 'On']]],
  ['Lines', 'lines', [['rows', 'Rows'], ['grid', 'Rows + columns']]],
  ['Height', 'height', [['fixed', 'Fixed'], ['fill', 'Fill screen']]],
]

function DisplayPanel({ eff, own, set, onClose, pos, admin, headerMode, setHeaderMode }) {
  const [scope, setScope] = useState('all')             // where a click goes: every table, or this one
  const row = (label, k, items) => (
    <div className="flex items-center gap-2">
      <span className="w-[72px] shrink-0 text-gray-500">{label}</span>
      <span className="inline-flex flex-wrap border border-gray-300 rounded overflow-hidden">
        {items.map(([v, t]) => (
          <button key={String(v)} onClick={() => set({ [k]: v }, scope)} aria-pressed={String(eff[k]) === String(v)}
            className={`px-2 py-0.5 border-l first:border-l-0 border-gray-300 ${String(eff[k]) === String(v) ? 'bg-indigo-50 text-indigo-700 font-semibold' : 'hover:bg-gray-50 text-gray-600'}`}>{t}</button>
        ))}
      </span>
      {own[k] != null && (
        <button onClick={() => set({ [k]: null }, 'table')} title="This table has its own choice — click to follow the all-tables setting again"
          className="text-[10px] text-amber-700 hover:underline whitespace-nowrap">this table ↺</button>
      )}
    </div>
  )
  const ownN = Object.keys(own).filter(k => own[k] != null).length
  return (
    <>
      <div onClick={onClose} className="fixed inset-0 z-[65]" />
      <div role="dialog" aria-label="Display" style={{ left: Math.max(8, Math.min(pos.x, window.innerWidth - 420)), top: Math.max(8, Math.min(pos.y + 4, window.innerHeight - 440)) }}
        className="fixed z-[66] w-[410px] bg-white border border-gray-200 rounded-lg shadow-xl p-3 text-xs space-y-1.5">
        <div className="flex items-center justify-between mb-1">
          <span className="font-semibold text-gray-600">Display</span>
          <button onClick={onClose} aria-label="Close"><X size={13} className="text-gray-400" /></button>
        </div>
        <div className="flex items-center gap-2 pb-1 border-b border-gray-100">
          <span className="w-[72px] shrink-0 text-gray-500">Apply to</span>
          <span className="inline-flex border border-gray-300 rounded overflow-hidden">
            {[['all', 'All tables'], ['table', 'This table only']].map(([v, t]) => (
              <button key={v} onClick={() => setScope(v)} aria-pressed={scope === v}
                className={`px-2 py-0.5 border-l first:border-l-0 border-gray-300 ${scope === v ? 'bg-indigo-600 text-white font-semibold' : 'hover:bg-gray-50 text-gray-600'}`}>{t}</button>
            ))}
          </span>
        </div>
        {DISPLAY_CHOICES.map(([label, k, items]) => <div key={k}>{row(label, k, items)}</div>)}
        {admin && (
          <div className="flex items-center gap-2 pt-1 border-t border-gray-100" title="Admins: headers with the names set in Settings › Header names (Shown), or the page's own names (Default) — on your screen only, every table">
            <span className="w-[72px] shrink-0 text-gray-500">Header names</span>
            <span className="inline-flex border border-gray-300 rounded overflow-hidden">
              {[['shown', 'Shown'], ['default', 'Default']].map(([v, t]) => (
                <button key={v} onClick={() => setHeaderMode(v)} aria-pressed={headerMode === v}
                  className={`px-2 py-0.5 border-l first:border-l-0 border-gray-300 ${headerMode === v ? 'bg-indigo-50 text-indigo-700 font-semibold' : 'hover:bg-gray-50 text-gray-600'}`}>{t}</button>
              ))}
            </span>
            <span className="text-[10px] text-gray-400">admins · your screen only</span>
          </div>
        )}
        <div className="flex gap-3 pt-1">
          {ownN > 0 && <button onClick={() => set(null, 'table')} className="text-amber-700 hover:underline">This table: follow all tables ({ownN})</button>}
          <button onClick={() => set(null, 'all')} className="text-gray-500 hover:underline">All tables back to default</button>
        </div>
        <div className="text-[10px] text-gray-400 pt-1">All tables: one choice for every table of the app, saved for your login (change once, every report follows; admins can make it everyone's default — the blue bar, or Settings › Table defaults › Display for all tables). This table only: kept for this table, marked "this table". Numbers apply to every figure, the TOTAL row too; hover a short figure for the exact one; the CSV always has exact figures. Fit to screen: compact look, the width filled; text cut with … (full text on hover), figures never cut.</div>
      </div>
    </>
  )
}

// ── named views (Table Standard 3.8, user 2026-11-27: "view format defined user wise so that can select as
// required"): the user's own views and the ones an admin published for everyone, pick / save / update / delete
function ViewsPanel({ pos, onClose, views, active, changed, admin, hasDefault, onPick, onDefault, onSaveAs, onUpdate, onPublish, onDelete }) {
  const item = (v, shared) => {
    const on = active && active.name === v.name && !!active.shared === shared
    const canDelete = !shared || admin
    return (
      <div key={`${shared ? 's' : 'm'}|${v.name}`} className={`group flex items-center gap-1 px-1.5 py-1 rounded ${on ? 'bg-indigo-50' : 'hover:bg-gray-50'}`}>
        <button onClick={() => onPick(v, shared)} title={`Show the table as "${v.name}"${v.by ? ` (saved by ${v.by}${v.at ? `, ${String(v.at).replace('T', ' ').slice(0, 16)} IST` : ''})` : ''}`}
          className="flex-1 min-w-0 flex items-center gap-1.5 text-left">
          <span className="w-3 shrink-0">{on && <Check size={11} className="text-indigo-600" />}</span>
          <span className={`truncate ${on ? 'font-semibold text-indigo-800' : 'text-gray-700'}`}>{v.name}</span>
          {on && changed && <span className="shrink-0 text-[10px] text-amber-700">changed</span>}
          {shared && v.by && <span className="shrink-0 ml-auto text-[10px] text-gray-400">by {v.by}</span>}
        </button>
        {canDelete && (
          <button onClick={() => onDelete(v, shared)} aria-label={`Delete the view ${v.name}`} title={shared ? 'Delete this view for everyone' : 'Delete this view'}
            className="shrink-0 p-0.5 rounded text-gray-300 hover:text-red-600 hover:bg-red-50"><Trash2 size={11} /></button>
        )}
      </div>
    )
  }
  const canUpdate = active && changed && (!active.shared || admin)
  return (
    <>
      <div onClick={onClose} className="fixed inset-0 z-[65]" />
      <div role="dialog" aria-label="Views" style={{ left: Math.max(8, Math.min(pos.x, window.innerWidth - 330)), top: Math.max(8, Math.min(pos.y + 4, window.innerHeight - 480)) }}
        className="fixed z-[66] w-[320px] max-h-[470px] overflow-auto bg-white border border-gray-200 rounded-lg shadow-xl p-2 text-xs space-y-1.5">
        <div className="flex items-center justify-between">
          <span className="font-semibold text-gray-600">Views of this table</span>
          <button onClick={onClose} aria-label="Close"><X size={13} className="text-gray-400" /></button>
        </div>
        <div>
          <div className="px-1.5 text-[10px] uppercase tracking-wide text-gray-400">Your views</div>
          {views.mine.length ? views.mine.map(v => item(v, false))
            : <div className="px-1.5 py-1 text-gray-400">None yet — save the layout you have now as a view.</div>}
        </div>
        {(views.shared.length > 0 || admin) && (
          <div>
            <div className="px-1.5 text-[10px] uppercase tracking-wide text-gray-400">For everyone (set by an admin)</div>
            {views.shared.length ? views.shared.map(v => item(v, true))
              : <div className="px-1.5 py-1 text-gray-400">None published yet.</div>}
          </div>
        )}
        <button onClick={onDefault} className="flex items-center gap-1.5 w-full text-left px-1.5 py-1 rounded hover:bg-gray-50 text-gray-700">
          <span className="w-3 shrink-0" /><RotateCcw size={11} className="text-gray-400" />{hasDefault ? 'Default view (set by the admin)' : 'Built-in view'}
        </button>
        <div className="border-t border-gray-100 pt-1.5 space-y-0.5">
          <button onClick={onSaveAs} className="flex items-center gap-1.5 w-full text-left px-1.5 py-1 rounded hover:bg-gray-50 text-indigo-700">
            <Save size={11} /> Save the layout as a new view…
          </button>
          {canUpdate && (
            <button onClick={onUpdate} className="flex items-center gap-1.5 w-full text-left px-1.5 py-1 rounded hover:bg-gray-50 text-indigo-700">
              <Save size={11} /> Update “{active.name}” with the layout you have now
            </button>
          )}
          {admin && (
            <button onClick={onPublish} className="flex items-center gap-1.5 w-full text-left px-1.5 py-1 rounded hover:bg-gray-50 text-indigo-700">
              <Users size={11} /> Publish the layout as a view for everyone…
            </button>
          )}
        </div>
        <div className="text-[10px] text-gray-400">A view keeps the columns shown, their order and widths, the column groups, the sort and this table&apos;s own Display choices (Display › This table only). Filters and search are not part of a view. Saved on the server for your login — any PC.</div>
      </div>
    </>
  )
}

// ── column picker: show / hide, move, find, reset ─────────────────────────
// With bands (column groups): one section per group in the table's group order — the group
// moves as a whole (↑ ↓ on its header), its columns move inside it; columns with no group first.
function ColumnPicker({ all, order, hidden, setOrder, setHidden, onClose, pos, bands, blocks, moveBlock, bandOf, onReset, setColBand, renameBand, ungroupBand, onRenameCol, onResetCol }) {
  const [find, setFind] = useState('')
  const byKey = Object.fromEntries(all.map(c => [c.key, c]))
  const grp = (k) => (bandOf ? bandOf(k) : null)
  // a column inside a group moves one place among that group's columns
  const move = (k, d) => {
    const i = order.indexOf(k)
    if (i < 1) return
    const g = grp(k)
    let j = i + d
    while (j > 0 && j < order.length && grp(order[j]) !== g) j += d
    if (j < 1 || j >= order.length) return
    const n = [...order]; [n[i], n[j]] = [n[j], n[i]]; setOrder(n)
  }
  const f = find.trim().toLowerCase()
  // bi = the column's block (a column outside a group = its own block: ↑ ↓ move it past the next column or whole group)
  const row = (k, bi) => byKey[k] && (!f || `${byKey[k].label} ${byKey[k].defaultLabel || ''}`.toLowerCase().includes(f)) && (
    <div key={k} className="flex items-center gap-1 px-1.5 py-0.5 border-b border-gray-50 hover:bg-gray-50">
      <input type="checkbox" checked={!hidden.includes(k)}
        onChange={e => setHidden(e.target.checked ? hidden.filter(x => x !== k) : [...hidden, k])} />
      <span className="flex-1 truncate" title={byKey[k].renamed ? `Shown as ${byKey[k].label} · default ${byKey[k].defaultLabel}` : (typeof byKey[k].tip === 'string' ? byKey[k].tip : undefined)}>
        {byKey[k].label}{byKey[k].renamed && <span className="ml-1 text-[10px] text-gray-400">({byKey[k].defaultLabel})</span>}
      </span>
      {onRenameCol && <button onClick={() => onRenameCol(byKey[k])} title="Rename this header for every user (admins)" aria-label={`Rename ${byKey[k].label}`} className="text-gray-400 hover:text-indigo-700"><Pencil size={10} /></button>}
      {onResetCol && byKey[k].named && <button onClick={() => onResetCol(byKey[k])} title="Back to the default header name" aria-label={`Default name for ${byKey[k].label}`} className="text-gray-400 hover:text-indigo-700"><RotateCcw size={10} /></button>}
      {setColBand && (
        <select value={grp(k) || ''} onChange={e => setColBand(k, e.target.value)} title="Group of this column: move it to another group, take it out, or start a new group"
          aria-label={`Group of ${byKey[k].label}`} className="max-w-[86px] text-[10px] border border-gray-200 rounded px-0.5 py-0 text-gray-600 bg-white">
          <option value="">— no group</option>
          {(bands || []).map(b => <option key={b.key} value={b.key}>{b.label}</option>)}
          <option value="__new">+ new group…</option>
        </select>
      )}
      {bi == null ? <>
        <button onClick={() => move(k, -1)} disabled={order.indexOf(k) <= 0} aria-label={`Move ${byKey[k].label} up`} className="text-gray-400 hover:text-gray-700 disabled:opacity-30"><ArrowUp size={11} /></button>
        <button onClick={() => move(k, 1)} disabled={order.indexOf(k) === 0} aria-label={`Move ${byKey[k].label} down`} className="text-gray-400 hover:text-gray-700 disabled:opacity-30"><ArrowDown size={11} /></button>
      </> : <>
        <button onClick={() => moveBlock(bi, -1)} disabled={bi <= 1} aria-label={`Move ${byKey[k].label} up`} className="text-gray-400 hover:text-gray-700 disabled:opacity-30"><ArrowUp size={11} /></button>
        <button onClick={() => moveBlock(bi, 1)} disabled={bi === 0 || bi === blocks.length - 1} aria-label={`Move ${byKey[k].label} down`} className="text-gray-400 hover:text-gray-700 disabled:opacity-30"><ArrowDown size={11} /></button>
      </>}
    </div>
  )
  const grouped = !!(bands && bands.length)
  return (
    <>
      <div onClick={onClose} className="fixed inset-0 z-[65]" />
      <div style={{ left: Math.max(8, Math.min(pos.x, window.innerWidth - 310)), top: Math.max(8, Math.min(pos.y + 4, window.innerHeight - 520)) }}
        className="fixed z-[66] w-[300px] bg-white border border-gray-200 rounded-lg shadow-xl p-2 text-xs">
        <div className="flex items-center justify-between mb-1">
          <span className="font-semibold text-gray-600">Columns · {order.length - hidden.length} of {order.length} shown</span>
          <button onClick={onClose} aria-label="Close"><X size={13} className="text-gray-400" /></button>
        </div>
        {order.length > 8 && (
          <input autoFocus value={find} onChange={e => setFind(e.target.value)} placeholder="Find a column"
            className="w-full mb-1 px-2 py-1 border border-gray-300 rounded focus:outline-none focus:border-indigo-400" />
        )}
        <div className="flex gap-3 mb-1">
          <button onClick={() => setHidden([])} className="text-indigo-600 hover:underline">Show all</button>
          <button onClick={() => setHidden(order.slice(1))} className="text-gray-500 hover:underline">Hide all</button>
          <button onClick={onReset} className="text-gray-500 hover:underline">Reset order</button>
        </div>
        <div className="max-h-[400px] overflow-auto border border-gray-100 rounded">
          {/* in the table's own order: a column outside a group, or a whole group with its columns */}
          {blocks.map((bl, bi) => {
            if (!bl.band) return row(bl.cols[0], bi)
            const bk = bl.band
            const b = bands.find(x => x.key === bk)
            const keys = bl.cols
            if (!b || !keys.length) return null
            const shownN = keys.filter(k => !hidden.includes(k)).length
            return (
              <div key={bk}>
                <div className={`flex items-center gap-1 px-1.5 py-1 border-y border-gray-200 font-semibold ${b.head || 'bg-gray-100'}`}>
                  <input type="checkbox" checked={shownN === keys.length} ref={el => { if (el) el.indeterminate = shownN > 0 && shownN < keys.length }}
                    onChange={e => setHidden(e.target.checked ? hidden.filter(x => !keys.includes(x)) : [...new Set([...hidden, ...keys])])}
                    aria-label={`Show or hide the ${b.label} group`} />
                  <span className="flex-1 truncate" title={b.tip}>{b.label} · {shownN}/{keys.length}</span>
                  {renameBand && <button onClick={() => renameBand(bk)} title="Rename the group" aria-label={`Rename the ${b.label} group`} className="opacity-60 hover:opacity-100"><Pencil size={10} /></button>}
                  {ungroupBand && <button onClick={() => ungroupBand(bk)} title="Ungroup: its columns stay, with no group" aria-label={`Ungroup ${b.label}`} className="opacity-60 hover:opacity-100"><Ungroup size={11} /></button>}
                  <button onClick={() => moveBlock(bi, -1)} disabled={bi <= 1} title="Move the whole group up (left in the table), past the column or group before it" aria-label={`Move the ${b.label} group up`} className="opacity-70 hover:opacity-100 disabled:opacity-20"><ArrowUp size={11} /></button>
                  <button onClick={() => moveBlock(bi, 1)} disabled={bi === 0 || bi === blocks.length - 1} title="Move the whole group down (right in the table), past the column or group after it" aria-label={`Move the ${b.label} group down`} className="opacity-70 hover:opacity-100 disabled:opacity-20"><ArrowDown size={11} /></button>
                </div>
                {keys.map(k => row(k, null))}
              </div>
            )
          })}
        </div>
        <div className="text-[10px] text-gray-400 mt-1">Any column can be hidden, the first one too (it stays first). The list is in the table’s order. {grouped ? 'A whole group moves with its ↑ ↓ past the column or group next to it (or drag its header in the table onto a column); a column in a group moves inside its group — or pick another group in its box (or drag its header onto a column of that group). ✎ renames a group, the last button ungroups it. ' : 'A column’s box puts it in a group (+ new group…). '}Drag a header to move it, drag its right edge to resize, double-click the edge to autofit.</div>
      </div>
    </>
  )
}

// ── the table ─────────────────────────────────────────────────────────────
// columns: [{ key, label, tip?, render?(row), value?(row), sortValue?(row), align?, w?, wrap?, nofilter?, band?, cls?,
//             head?, noexport? }]
//   head: a node drawn in the header instead of the label (e.g. a select-all checkbox) — no sort click;
//   the label stays the column's name in Columns.  noexport: left out of the CSV
//   align 'right' = a figure column: right-aligned, Display number format, min–max filter
// bands: [{ key, label, tip, head, th, line }] — columns with a band are kept
// together band by band, under a header row naming the band
// exportExtra: [{ label, onClick, title?, note? }] — more items in Export ▾ (e.g. the server's Excel file), so the
// page needs no Export button of its own next to the table's (2026-12-01, FA & CONS MBQ had two)
// exportPage: the page whose Export action shows Export ▾; prefsPrefix + id = the
// localStorage key of the layout (widths, hidden, order, sort, own filters / search)
// filters / onFilters, search / onSearch: optional — the page holds them (shared by
// several tables, a filter on a key the table lacks is ignored); else kept here
// totals(shownRows) → { columnKey: number | text | node }: a TOTAL row under the header (stays in view);
// a number (or text that is only a number) is drawn in Display › Numbers, like the cells
// wrapHeader / compact / stickyFirst / fit: the page's defaults for Display › Headers, Numbers (k),
// Freeze (1) and Width (Fit to screen — e.g. small summary tables side by side); the user's Display choice wins
// cap: no longer used — more than WIN_MIN rows are drawn as they scroll into view, every row
// reachable (kept so older pages still pass it); scrollToKey: a row key to bring into view
// (it need not be drawn yet); defaultSort { key, dir }: the sort until the user picks one;
// defaultHidden: column keys hidden until the user shows them (Columns; Reset hides them again);
// column cls: extra cell classes. slim: the toolbar is the search and one "Table ▾" menu (Columns, Display,
// Autofit, Full screen, CSV, Reset) — for tables inside a detail window, where several stack.
// Widths: the user's own (drag an edge) win, then the data's (every other column is fitted
// to its content when the rows arrive and again when the page gives other rows — not on the
// table's own filters), then the page's c.w. Autofit fits every shown column again (c.w too);
// double-click an edge fits one.
export function GhTable({ id, rows, columns: columnsPage, onRowClick, rowKey = (r, i) => i, maxHeight = '62vh',
  emptyText = 'No rows', csvName, toolbar, stickyFirst, rowClass, initialFilters, bands: bandsIn,
  exportPage = GH_PAGE, prefsPrefix = 'gridHierarchyReport.table.', filters: filtersIn, onFilters, search, onSearch, totals,
  wrapHeader, headerMin = 58, compact, fit, cap, defaultSort, displayFrom, scrollToKey, defaultHidden, slim,
  sortState, onSortState, server, exportExtra, ssn }) {   // eslint-disable-line no-unused-vars
  // SSN (Table Standard 3.10, user 2026-12-09 "add ssn column in all reports"): a report table with article rows and
  // no SSN of its own gets one next to GEN_ART (after CLR) / VAR_ART — the article master's season (articleSsn.jsx);
  // ssn = true / false forces it on / off. Not for server tables (their filters run on the server).
  const ssnVer = useSsnVersion()
  const ssnRowsKey = rows?.length ? `${rows.length > 0}|${Object.keys(rows[0] || {}).join(',')}` : ''
  const ssnSpot = useMemo(() => (server ? null : ssnSpotOf(columnsPage, ssn, rows)),
    [columnsPage, ssn, server, ssnRowsKey])   // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { askSsnForRows(ssnSpot, rows) }, [ssnSpot, rows])
  const columnsIn = useMemo(() => (ssnSpot ? withSsnColumn(columnsPage, ssnSpot, ssnVer) : columnsPage),
    [columnsPage, ssnSpot, ssnVer])
  const can = useAuthStore(s => s.can)
  const canExport = can(exportPage, 'EXPORT')
  // layout from the server (my view, else the admin default — store/tablePrefs), filters / search from this browser
  const tid = prefsPrefix + id
  const tp = useTablePrefs()
  const prefs = useMemo(() => {
    const local = readPrefs(tid)
    const saved = layoutFor(tid).prefs
    return { ...(saved || (tablePrefs().loaded ? {} : local)), filters: local.filters, q: local.q }
  }, [tid])   // eslint-disable-line react-hooks/exhaustive-deps
  // the user's group edits (Columns): a column moved to another group / out of its group, new groups, new names
  const [bandMap, setBandMap] = useState(prefs.bandMap || {})        // { columnKey: bandKey | '' }
  const [userBands, setUserBands] = useState(prefs.userBands || [])  // [{ key, label }]
  const [bandNames, setBandNames] = useState(prefs.bandNames || {})  // { bandKey: label }
  const bands = useMemo(() => {
    const base = (bandsIn || []).map(b => (bandNames[b.key] ? { ...b, label: bandNames[b.key] } : b))
    const extra = userBands.map(u => ({ key: u.key, label: bandNames[u.key] || u.label, head: 'bg-slate-200 text-slate-800',
      th: 'bg-slate-100 text-slate-700', line: 'border-l-slate-400', tip: 'A group you made (Columns)' }))
    const out = [...base, ...extra]
    return out.length ? out : null
  }, [bandsIn, userBands, bandNames])
  // header names (Settings › Header names; user 2026-11-30): an admin's shown name over the page's own (defaultLabel);
  // admins may look at the page's own names on their screen (Display › Header names: Default). named = the column has
  // a shown name, renamed = it shows it now
  const gdNames = useGlobalDisplay()
  const names = tp.colNames?.[tid] || NO_NAMES
  const headerMode = tp.admin && gdNames.headerNames === 'default' ? 'default' : 'shown'
  const columns = useMemo(() => columnsIn.map(c => {
    const nm = names[c.key]
    const banded = c.key in bandMap ? { band: bandMap[c.key] || undefined } : {}
    return { ...c, ...banded, defaultLabel: c.label, named: !!nm, shownName: nm || null, renamed: !!nm && headerMode === 'shown',
             ...(nm && headerMode === 'shown' ? { label: nm } : {}) }
  }), [columnsIn, bandMap, names, headerMode])
  // the header directory learns this table's columns (once per session; every user's browser)
  const colSig = columnsIn.map(c => `${c.key}=${typeof c.label === 'string' ? c.label : ''}`).join(';')
  useEffect(() => {
    const t = setTimeout(() => reportColumns(tid, columnsIn.filter(c => c.key != null && c.key !== '')
      .map(c => ({ key: String(c.key), label: typeof c.label === 'string' ? c.label : String(c.key) })), { label: csvName || id }), 1500)
    return () => clearTimeout(t)
  }, [tid, colSig, tp.loaded])   // eslint-disable-line react-hooks/exhaustive-deps
  // Display: this table's own choices over what it was opened from over the defaults
  const parent = useContext(GhCtx)
  const inherited = useMemo(() => {
    const src = parent?.display || (displayFrom ? readPrefs(prefsPrefix + displayFrom).display : null) || {}
    return Object.fromEntries(INHERITED.filter(k => src[k] != null).map(k => [k, src[k]]))
  }, [parent, displayFrom, prefsPrefix])
  // a table's own Display choices from before 2026-11-19 (each table kept its own) are dropped once, so
  // every table follows the all-tables Display; "This table only" choices since are kept (dv 2)
  const gd = useGlobalDisplay()
  const [ownDisplay, setOwnDisplay] = useState(prefs.dv === DISPLAY_V ? (prefs.display || {}) : {})
  // scope 'all': every table (this table's own choice of those keys goes); 'table': this table only;
  // patch null: drop all the scope's choices; a key set to null: drop that choice
  const setDisplay = useCallback((patch, scope = 'table') => {
    if (scope === 'all') {
      setGlobalDisplay(patch)
      if (tablePrefs().admin && patch) setAllChanged(true)
      if (patch) setOwnDisplay(d => { const n = { ...d }; Object.keys(patch).forEach(k => { delete n[k] }); return n })
      return
    }
    setOwnDisplay(d => (patch === null ? {} : Object.fromEntries(Object.entries({ ...d, ...patch }).filter(([, v]) => v != null))))
  }, [])
  const display = { ...DISPLAY_DEFAULT, ...gd, ...inherited, ...ownDisplay }
  // Display › Long text the user picked (this table, what it opened from, or all tables) decides for every
  // column — One line unwraps a column the page marks wrap too (user 2026-11-30: "selected one line but still
  // wrap"); nothing picked → the page's own wrap columns wrap
  const longPicked = ownDisplay.longText ?? inherited.longText ?? gd.longText ?? null
  const eff = {
    ...display,
    numbers: display.numbers ?? (compact ? 'k' : 'full'),
    headers: display.headers ?? (wrapHeader ? 'wrap' : 'line'),
    freeze: display.freeze ?? (stickyFirst ? 1 : 0),
    // a width the user picked (this table, or all tables) wins over the page's Fit to screen default
    width: ownDisplay.width ?? gd.width ?? (fit ? 'fit' : display.width),
  }
  const ctxValue = useMemo(() => ({ numbers: eff.numbers, display: Object.fromEntries(INHERITED.map(k => [k, eff[k]])) }),
    [eff.numbers, eff.rows, eff.text, eff.headers, eff.longText, eff.zebra, eff.lines])   // eslint-disable-line react-hooks/exhaustive-deps
  const fitOn = eff.width === 'fit'          // Fit to screen (Display › Width / toolbar)
  const headWrap = eff.headers === 'wrap' || fitOn   // fitted to the screen, headers wrap in their columns
  const [ownSort, setOwnSort] = useState(prefs.sort || defaultSort || null)      // { key, dir }
  const sort = sortState !== undefined ? sortState : ownSort      // the page may hold the sort (server mode)
  const setSort = onSortState ?? setOwnSort
  const [ownFilters, setOwnFilters] = useState(initialFilters || prefs.filters || {})
  const filters = filtersIn ?? ownFilters
  const setFilters = onFilters ?? setOwnFilters
  const [pop, setPop] = useState(null)              // { key, pos }
  const [picker, setPicker] = useState(null)        // { pos }
  const [disp, setDisp] = useState(null)            // { pos }
  const [exp, setExp] = useState(false)
  const [full, setFull] = useState(false)
  // inside a module (GhFullHost) Full screen is the module's: the table stays in it, the module goes full screen
  const host = useContext(GhFullHost)
  const rootRef = useRef(null)
  const isFull = host ? !!host.full : full
  const toggleFull = () => (host ? host.toggle(rootRef.current) : setFull(f => !f))
  const [viewsPop, setViewsPop] = useState(null)    // { pos } of the Views panel
  const [view, setView] = useState(prefs.view || null)   // the named view on the table: { name, shared }
  const [menu, setMenu] = useState(null)            // slim: the Table ▾ menu, { x, y } of its button
  const [ownQ, setOwnQ] = useState(prefs.q || '')
  const [ownQApplied, setOwnQApplied] = useState(prefs.q || '')
  useEffect(() => {   // search runs once typing pauses
    if (search != null) return undefined
    const t = setTimeout(() => setOwnQApplied(ownQ), 250)
    return () => clearTimeout(t)
  }, [ownQ, search])
  const q = search ?? ownQ
  const setQ = onSearch ?? setOwnQ
  const qApplied = search ?? ownQApplied
  const [widths, setWidths] = useState((prefs.v >= PREFS_V && prefs.widths) || {})   // the user's own
  const [autoW, setAutoW] = useState({})                                               // fitted to the data
  // defaultHidden: hidden until shown; one the saved layout has never had (a column that only some
  // data brings) starts hidden too
  const [hidden, setHidden] = useState(() => {
    if (!prefs.hidden) return defaultHidden || []
    const seen = new Set(prefs.order || [])
    return [...prefs.hidden, ...(defaultHidden || []).filter(k => !seen.has(k) && !prefs.hidden.includes(k))]
  })
  const setHiddenSafe = (h) => setHidden(columns.every(c => h.includes(c.key)) ? h.filter(k => k !== columns[0]?.key) : h)
  const [order, setOrder] = useState(prefs.order || [])
  const [bandOrder, setBandOrder] = useState(prefs.bandOrder || [])   // the user's order of the column groups
  const drag = useRef(null)
  const moving = useRef(null)
  const movingBand = useRef(null)
  const headRef = useRef(null)
  const [lefts, setLefts] = useState([])

  // keep the saved order, add columns that are new since, drop ones that went away
  const allKeys = columns.map(c => c.key)
  // a column that is new since the layout was saved goes next to its neighbour
  const fullOrder = useMemo(() => {
    const out = order.filter(k => allKeys.includes(k))
    allKeys.forEach((k, i) => {
      if (out.includes(k)) return
      const prev = allKeys.slice(0, i).reverse().find(p => out.includes(p))
      out.splice(prev ? out.indexOf(prev) + 1 : 0, 0, k)
    })
    const first = allKeys[0]
    return [first, ...out.filter(k => k !== first)]
  }, [order, allKeys.join('|')])   // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    writePrefs(tid, { ...(filtersIn == null ? { filters: ownFilters } : {}), ...(search == null ? { q: ownQApplied } : {}) })
  }, [tid, ownFilters, ownQApplied, filtersIn, search])
  // the layout as the server keeps it (order = the user's own moves only, not the columns the data brings)
  const layout = useMemo(() => ({ v: PREFS_V, dv: DISPLAY_V, widths, hidden, order, bandOrder, sort: ownSort, display: ownDisplay, bandMap, userBands, bandNames,
    ...(view ? { view } : {}) }),
    [widths, hidden, order, bandOrder, ownSort, ownDisplay, bandMap, userBands, bandNames, view])
  const layoutSig = JSON.stringify(layout)
  // what is already saved / shown (first run, Back to default, Save for everyone); '__apply__': the next layout
  // is a saved one, not saved again; '__view__': a named view was put on — saved as my view, nobody asked
  const savedSig = useRef(null)
  const [changed, setChanged] = useState(false)   // this table was changed here (the admin is asked: everyone or only me)
  useEffect(() => {
    const s = savedSig.current
    if (s === null || s === '__apply__' || s === layoutSig) { savedSig.current = layoutSig; return }
    savedSig.current = layoutSig
    saveMine(tid, layout, { label: csvName || id })
    if (s !== '__view__') setChanged(true)
  }, [layoutSig])   // eslint-disable-line react-hooks/exhaustive-deps
  const isAdmin = tp.admin
  // ── header names (admins): double-click a header (or right-click › Rename) → type → Enter; empty = the default ──
  const [editKey, setEditKey] = useState(null)
  const [headMenu, setHeadMenu] = useState(null)          // { key, x, y } — right-click on a header (admins)
  const clickT = useRef(null)
  useEffect(() => () => clearTimeout(clickT.current), [])
  // admins: a single click sorts a moment later, so a double-click renames without sorting twice
  const headClick = (k) => {
    if (!isAdmin) { onSort(k); return }
    clearTimeout(clickT.current)
    clickT.current = setTimeout(() => onSort(k), 260)
  }
  const headDbl = (c) => { if (!isAdmin || c.head) return; clearTimeout(clickT.current); tipRef.current?.hide(); setEditKey(c.key) }
  const saveColName = async (c, raw) => {
    const name = String(raw ?? '').replace(/\s+/g, ' ').trim()
    if (name.length > 60) { toast.error('A header name can have at most 60 characters'); return }
    if (name === (names[c.key] || '') || (!names[c.key] && name === c.defaultLabel)) return
    try {
      await setColNames([{ table_id: tid, col_key: c.key, name, default_label: typeof c.defaultLabel === 'string' ? c.defaultLabel : c.key,
                           table_label: csvName || id, page: window.location.pathname }])
      toast.success(name ? `Header renamed for every user: ${name}` : `Header back to its default name: ${c.defaultLabel}`)
    } catch { /* toast by api */ }
  }
  const renameByDialog = async (c) => {
    setHeadMenu(null)
    const v = await promptDialog({
      title: `Rename the header “${c.label}”`,
      subtitle: `Every user sees the new name on this table. Default name: ${c.defaultLabel} · internal name: ${c.key}. Leave it empty for the default name.`,
      input: { label: 'Header name', defaultValue: names[c.key] || '', optional: true }, confirmLabel: 'Save name',
    })
    if (v !== null) await saveColName(c, v)
  }
  const own = !!tp.mine[tid]
  const hasDefault = !!tp.defaults[tid]
  // put a saved layout on the table; mark: '__apply__' (Back to default — not saved as my view) or
  // '__view__' (a named view — saved as my view with its name, without the admin's everyone / only me bar)
  const applyLayout = (p, mark = '__apply__', v = null) => {
    const q = p || {}
    savedSig.current = mark
    setWidths((q.v >= PREFS_V && q.widths) || {}); setAutoW({})
    setHidden(q.hidden || defaultHidden || []); setOrder(q.order || []); setBandOrder(q.bandOrder || [])
    setOwnSort(q.sort || defaultSort || null); setOwnDisplay(q.dv === DISPLAY_V ? (q.display || {}) : {})
    setBandMap(q.bandMap || {}); setUserBands(q.userBands || []); setBandNames(q.bandNames || {})
    setView(v)
  }
  // the applied layout is the saved one (also when a view put on changed nothing)
  useEffect(() => { if (savedSig.current === '__apply__' || savedSig.current === '__view__') savedSig.current = layoutSig })
  const backToDefault = () => { clearMine(tid); applyLayout(tablePrefs().defaults[tid]?.prefs); setChanged(false) }
  const saveForEveryone = async () => {
    try { await saveDefault(tid, layoutOnly(layout), { label: csvName || id }); savedSig.current = layoutSig; setChanged(false) } catch { /* toast by api */ }
  }
  // ── named views: the table's own and those published for everyone; the one on the table and whether the
  // layout moved away from it since
  const views = viewsOf(tid)
  const activeView = view && (view.shared ? views.shared : views.mine).find(x => x.name === view.name)
  const viewChanged = !!activeView && !sameLayout(layout, activeView.prefs)
  const pickView = (v, shared) => { setViewsPop(null); applyLayout(v.prefs, '__view__', { name: v.name, shared }); setChanged(false) }
  const viewName = async ({ shared }) => {
    const list = shared ? views.shared : views.mine
    const name = await promptDialog({
      title: shared ? 'Publish this layout as a view for everyone' : 'Save this layout as a view',
      subtitle: shared ? 'Every user can pick it from Views. The default view and their own views stay as they are.'
        : 'Pick it from Views any time, on any PC. The columns, their order and widths, groups, sort and this table’s own Display are kept.',
      input: { label: 'View name', defaultValue: view && !!view.shared === shared ? view.name : '' },
      confirmLabel: shared ? 'Publish' : 'Save view',
    })
    const n = (name || '').replace(/\s+/g, ' ').trim()
    if (!n) return null
    if (n.length > 60) { toast.error('A view name can have at most 60 characters'); return null }
    if (list.some(x => x.name === n) && !await confirmDialog({
      tone: 'warn', title: `Replace the view “${n}”?`,
      body: shared ? 'Everyone who picks it gets this layout from now on.' : 'It gets the layout you have now.',
      confirmLabel: 'Replace',
    })) return null
    return n
  }
  const storeView = async (n, shared) => {
    try {
      await saveView(tid, n, layoutOnly(layout), { shared, label: csvName || id })
      savedSig.current = '__view__'
      setView({ name: n, shared })
      setChanged(false)
      toast.success(shared ? `View “${n}” published for everyone` : `View “${n}” saved`)
    } catch { /* toast by api */ }
  }
  const saveAsView = async (shared = false) => { setViewsPop(null); const n = await viewName({ shared }); if (n) await storeView(n, shared) }
  const updateView = async () => { setViewsPop(null); if (activeView) await storeView(activeView.name, !!view.shared) }
  const removeView = async (v, shared) => {
    setViewsPop(null)
    if (!await confirmDialog({
      tone: 'danger', title: `Delete the view “${v.name}”?`,
      body: `${shared ? 'It goes for every user. ' : ''}The table keeps the layout it has now. This can't be undone.`,
      confirmLabel: 'Delete view',
    })) return
    try {
      await deleteView(tid, v.name, { shared })
      if (view && view.name === v.name && !!view.shared === shared) { savedSig.current = '__view__'; setView(null) }
      toast.success(`View “${v.name}” deleted`)
    } catch { /* toast by api */ }
  }
  const openViews = (e) => { const b = e.currentTarget.getBoundingClientRect(); setViewsPop(p => (p ? null : { pos: { x: b.left, y: b.bottom } })) }
  // Display for all tables changed by an admin → ask: everyone's default or only me
  const [allChanged, setAllChanged] = useState(false)
  const saveAllForEveryone = async () => {
    try { const { headerNames, ...d } = allTablesDisplay(); await saveDefault(ALL_TABLES, d, { label: 'All tables' }); setAllChanged(false) } catch { /* toast by api */ }   // eslint-disable-line no-unused-vars
  }

  const byKey = useMemo(() => Object.fromEntries(columns.map(c => [c.key, c])), [columns])
  // the groups in the user's order (saved order, a group new since goes next to its neighbour)
  const effBands = useMemo(() => {
    if (!bands) return []
    const keys = bands.map(b => b.key)
    const out = bandOrder.filter(k => keys.includes(k))
    keys.forEach((k, i) => {
      if (out.includes(k)) return
      const prev = keys.slice(0, i).reverse().find(p => out.includes(p))
      out.splice(prev ? out.indexOf(prev) + 1 : 0, 0, k)
    })
    return out
  }, [bands, bandOrder])
  const bandBy = useMemo(() => Object.fromEntries((bands || []).map(b => [b.key, { ...b, i: effBands.indexOf(b.key) }])), [bands, effBands])
  const bandOfKey = useCallback((k) => (bandBy[byKey[k]?.band] ? byKey[k].band : null), [bandBy, byKey])
  // every column in the order the table shows it, hidden ones too: the banded columns' places are filled
  // band by band (a band keeps its own order), so a hidden column never moves the others
  const resolved = useMemo(() => {
    if (!bands) return fullOrder
    const banded = fullOrder.filter(k => bandBy[byKey[k]?.band]).sort((a, b) => bandBy[byKey[a].band].i - bandBy[byKey[b].band].i)
    let j = 0
    return fullOrder.map(k => (bandBy[byKey[k]?.band] ? banded[j++] : k))
  }, [fullOrder, byKey, bands, bandBy])
  // the table as blocks (user 2026-11-27, "set sequence of group also"): each column outside a group is a block,
  // each group is one block at its own place — Columns lists them in this order and ↑ ↓ / ‹ › / drag move a block
  // past its neighbour, so a group can stand before or after any column (STK_TTL first, then its SLOC split)
  const blocks = useMemo(() => {
    const out = [], seen = {}
    resolved.forEach(k => {
      const bk = bands ? bandOfKey(k) : null
      if (!bk) { out.push({ key: k, cols: [k] }); return }
      if (seen[bk]) { seen[bk].cols.push(k); return }
      seen[bk] = { key: `band:${bk}`, band: bk, cols: [k] }
      out.push(seen[bk])
    })
    return out
  }, [resolved, bands, bandOfKey])
  const putBlocks = useCallback((n) => {     // the order and the group order both follow the blocks
    setOrder(n.flatMap(b => b.cols))
    setBandOrder(n.filter(b => b.band).map(b => b.band))
  }, [])
  // the first column stays first: block 0 never moves and nothing moves in front of it
  const moveBlock = useCallback((i, d) => {
    const j = i + d
    if (i < 1 || j < 1 || j >= blocks.length) return
    const n = [...blocks]; [n[i], n[j]] = [n[j], n[i]]; putBlocks(n)
  }, [blocks, putBlocks])
  const blockAt = useCallback((bk) => blocks.findIndex(b => b.band === bk), [blocks])
  const moveBand = useCallback((k, d) => moveBlock(blockAt(k), d), [moveBlock, blockAt])
  // a group's header dropped on a block (a group's header, or any column): it goes there — after it when that is to its right
  const dropBandOn = (toIdx) => {
    const from = movingBand.current; movingBand.current = null
    const fi = blockAt(from)
    if (!from || fi < 1 || toIdx < 1 || toIdx === fi) return
    const n = blocks.filter((_, x) => x !== fi)
    const to = n.indexOf(blocks[toIdx])
    n.splice(fi < toIdx ? to + 1 : to, 0, blocks[fi])
    putBlocks(n)
  }
  const dropBand = (k) => dropBandOn(blockAt(k))
  const visible = useMemo(() => resolved.filter(k => !hidden.includes(k)).map(k => byKey[k]).filter(Boolean),
    [resolved, hidden, byKey])
  const freeze = Math.min(eff.freeze || 0, visible.length)
  const bandOfCol = (i) => bandBy[visible[i]?.band] || null
  // a line where the band changes (into, out of or between bands)
  const bandLine = (i) => {
    if (!bands || i === 0) return ''
    const b = bandOfCol(i), p = bandOfCol(i - 1)
    if (b?.key === p?.key) return ''
    return `border-l-2 ${(b || p).line}`
  }
  const bandRuns = useMemo(() => {
    if (!bands || !visible.some(c => bandBy[c.band])) return null
    const runs = []
    visible.forEach((c, i) => {
      const b = bandBy[c.band] || null
      const last = runs[runs.length - 1]
      // a run never crosses the frozen edge, so the frozen columns keep their own group header
      if (last && last.b?.key === b?.key && (i < freeze) === (last.i < freeze)) last.n += 1
      else runs.push({ b, n: 1, i })
    })
    return runs
  }, [visible, bands, bandBy, freeze])

  const valOf = useCallback((c, r) => (c.value ? c.value(r) : r[c.key]), [])
  const shown = useMemo(() => {
    if (server) return rows      // the server filtered, searched and sorted every row already
    // only the columns with a filter are checked (12k rows × 60 columns otherwise)
    const on = columns.filter(c => filterActive(filters[c.key]))
    let out = on.length ? rows.filter(r => on.every(c => passColumn(filters[c.key], valOf(c, r)))) : rows
    if (qApplied.trim()) out = out.filter(r => matchGlobal(qApplied, columns.map(c => valOf(c, r))))
    if (sort) {
      const c = byKey[sort.key]
      if (c) {
        const num = (x) => (typeof x === 'number' ? x : isBlank(x) ? null : Number.isFinite(+x) ? +x : null)
        const get = c.sortValue || ((r) => valOf(c, r))   // sortValue: order by something else than what shows
        out = [...out].sort((a, b) => {
          const x = get(a), y = get(b)
          // blanks last whichever way the column is sorted; HB2 before HB10
          if (isBlank(x) || isBlank(y)) return isBlank(x) === isBlank(y) ? 0 : isBlank(x) ? 1 : -1
          const nx = num(x), ny = num(y)
          const d = nx != null && ny != null ? nx - ny : coll.compare(String(x), String(y))
          return sort.dir === 'asc' ? d : -d
        })
      }
    }
    return out
  }, [rows, columns, byKey, filters, qApplied, sort, valOf, server])

  // cascading filters (Table Standard 5.7): the open filter lists the values of the rows that
  // pass every OTHER column's filter and the search, with how many rows each has
  const popValues = useMemo(() => {
    if (!pop) return null
    const sv = server?.valuesOf?.(pop.key)      // server mode: the values of every row, not only those loaded
    if (sv) {
      const counts = new Map(sv.values.map((v, i) => [v, sv.counts?.[i] ?? 0]))
      for (const v of filters[pop.key]?.sel || []) if (!counts.has(v)) counts.set(v, 0)
      return { values: [...counts.keys()], counts, note: sv.note }
    }
    return cascadeValues(rows, columns, filters, pop.key, valOf, qApplied)
  }, [pop, rows, columns, filters, valOf, qApplied, server])
  const popNarrowed = !!pop && (!!qApplied.trim() || columns.some(c => c.key !== pop.key && filterActive(filters[c.key])))

  // the frozen columns' left offsets, measured from the header row
  useLayoutEffect(() => {
    const tr = headRef.current
    const ls = []
    if (freeze && tr) { let x = 0; [...tr.children].slice(0, freeze).forEach(th => { ls.push(x); x += th.getBoundingClientRect().width }) }
    if (ls.join() !== lefts.join()) setLefts(ls)
  })
  const frozen = (i) => (i < freeze ? { position: 'sticky', left: lefts[i] ?? 0 } : null)
  const frozenEdge = (i) => (freeze && i === freeze - 1 ? 'shadow-[inset_-1px_0_0_#d1d5db]' : '')

  // a TOTAL cell in the table's number format (Display › Numbers, 2026-11-18): a figure, or a figure the
  // page wrote as text ("12,34,567"), is drawn like the rows' figures (exact on hover); other text
  // (a %, a word) as it is. Full keeps the page's own text (its decimals).
  const totalCell = (v) => {
    if (v == null || v === '') return ''
    const n = typeof v === 'number' ? v : (typeof v === 'string' && /^-?[\d,]+(\.\d+)?$/.test(v.trim()) ? Number(v.replace(/,/g, '')) : NaN)
    if (!Number.isFinite(n) || (eff.numbers === 'full' && typeof v === 'string')) return v
    return <Fig v={n} />
  }
  // the TOTAL row, worked out once per set of rows (not on every scroll / popup)
  const totalsRow = useMemo(() => (totals && shown.length ? totals(shown) || {} : null), [totals, shown])

  // ── rows in view: more than WIN_MIN → draw the window [first, last) and spacers for the rest
  const scrollRef = useRef(null)
  const tipRef = useRef(null)          // the header tip card (a table, Table Standard 7.3) — its own state
  const bodyRef = useRef(null)
  const [win, setWin] = useState({ top: 0, h: 600 })      // the box's scrollTop and height
  const [boxW, setBoxW] = useState(0)                     // the box's width (Fit to screen)
  const [rowH, setRowH] = useState(24)                    // measured average row height
  const windowed = shown.length > WIN_MIN
  const first = windowed ? Math.min(Math.max(0, Math.floor(win.top / rowH) - OVERSCAN), Math.max(0, shown.length - 1)) : 0
  const last = windowed ? Math.min(shown.length, Math.ceil((win.top + win.h) / rowH) + OVERSCAN) : shown.length
  const syncWin = useCallback(() => {
    const el = scrollRef.current
    if (el) setWin(w => (w.top === el.scrollTop && w.h === el.clientHeight ? w : { top: el.scrollTop, h: el.clientHeight }))
    if (el) setBoxW(bw => (bw === el.clientWidth ? bw : el.clientWidth))
  }, [])
  // scrolling redraws only when the view has moved a few rows (the overscan covers the rest)
  const onScroll = useCallback((e) => {
    const el = e.currentTarget
    const top = el.scrollTop, h = el.clientHeight
    setWin(w => (Math.abs(w.top - top) < rowH * 4 && w.h === h ? w : { top, h }))
  }, [rowH])
  useLayoutEffect(() => {
    syncWin()
    const el = scrollRef.current
    const ro = el && typeof ResizeObserver !== 'undefined' ? new ResizeObserver(syncWin) : null
    if (ro) ro.observe(el)
    return () => ro?.disconnect()
  }, [full, syncWin])
  useLayoutEffect(() => { syncWin() }, [shown, syncWin])    // a filter / sort can move the box's scroll
  // the rows' average height (wrapped text makes rows taller). Every row drawn so far counts, each with its
  // own last measured height — not only the rows in the window: the window depends on rowH, so with tall
  // (wrapped) and short rows mixed its own average could swing between two values for ever → React error
  // 185 "Maximum update depth exceeded" (Size A list, 257 rows scrolled half way, 2026-11-30). Kept per set
  // of rows and look; a few new averages per moment at most, so no table can loop
  const rowHs = useRef({ sig: '', map: new Map(), sum: 0 })
  const rowHTries = useRef({ n: 0, t: 0 })
  useLayoutEffect(() => {
    const tb = bodyRef.current
    if (!windowed || !tb) return
    const trs = tb.querySelectorAll('tr[data-rk]')
    if (trs.length < 2) return
    const m = rowHs.current
    const sig = `${dataSig}|${lookSig}`
    if (m.sig !== sig) { m.sig = sig; m.map = new Map(); m.sum = 0 }
    trs.forEach(tr => {
      const h = tr.offsetHeight
      const old = m.map.get(tr.dataset.rk)
      if (old !== h) { m.sum += h - (old ?? 0); m.map.set(tr.dataset.rk, h) }
    })
    const avg = m.sum / m.map.size
    if (!(avg > 8) || Math.abs(avg - rowH) <= 0.5) return
    const tries = rowHTries.current
    if (tries.n >= 4) return
    tries.n += 1
    if (!tries.t) tries.t = setTimeout(() => { tries.n = 0; tries.t = 0 }, 0)
    setRowH(avg)
  })
  useEffect(() => () => clearTimeout(rowHTries.current.t), [])
  // a row the page wants seen (e.g. back from another page) — drawn once it is in the window
  useEffect(() => {
    if (scrollToKey == null || scrollToKey === '') return
    const el = scrollRef.current
    const i = shown.findIndex((r, j) => String(rowKey(r, j)) === String(scrollToKey))
    if (!el || i < 0) return
    el.scrollTop = Math.max(0, i * rowH - el.clientHeight / 2)
    syncWin()
  }, [scrollToKey, shown])   // eslint-disable-line react-hooks/exhaustive-deps

  // ── widths. Fitting: the columns in `fitting` render once with no width at all (header words
  // whole, text on one line, no header minimum) and their measured width becomes their width.
  // A windowed table also draws, unseen and for that one measure only, each column's row with
  // the longest value, so rows out of view count too. Drawn and measured before the browser
  // paints — the table never shows unfitted.
  const [fitting, setFitting] = useState(null)
  const isFit = (k) => !!fitting && fitting.includes(k)
  const widthOf = (c) => (isFit(c.key) ? null : (widths[c.key] ?? autoW[c.key] ?? c.w))
  // Fit to screen: each shown column gets its share of the box by its own width (dragged, fitted or
  // the page's), at least FIT_SCREEN_MIN — so the whole table sits on the screen, wider or narrower
  const fitW = (() => {
    if (!fitOn || !boxW || !visible.length) return null
    const avail = boxW - 2
    const base = visible.map(c => autoW[c.key] ?? widths[c.key] ?? c.w ?? 80)   // measured compact first
    const total = base.reduce((a, b) => a + b, 0)
    if (!total) return null
    let ws
    if (total <= avail) {
      ws = base.map(b => Math.floor(b * avail / total))                     // room: stretch to fill
    } else {
      // too wide: figures keep their width (a cut figure misleads); text columns give room, down to
      // FIT_TEXT_MIN of their width (≥ FIT_SCREEN_MIN px), cut text ends in … with the full text on hover
      // figures, the first shown column and short text (codes, dates: up to FIT_TEXT_KEEP) keep their width
      const fig = visible.map((c, i) => c.align === 'right' || i === 0 || (base[i] || 0) <= FIT_TEXT_KEEP)
      const figSum = base.reduce((a, b, i) => a + (fig[i] ? b : 0), 0)
      const textSum = total - figSum
      const f = textSum ? Math.max(0, (avail - figSum) / textSum) : 1
      ws = base.map((b, i) => (fig[i] ? b : Math.max(FIT_TEXT_KEEP, Math.floor(b * Math.max(FIT_TEXT_MIN, Math.min(1, f))))))
    }
    const w = {}
    visible.forEach((c, i) => { w[c.key] = ws[i] })
    const sum = ws.reduce((a, b) => a + b, 0)
    return { w, sum, over: sum > avail + 1 }
  })()
  const fixedFit = !!fitW && !fitting                    // the widths hold: fixed layout, cut text ends in …
  const widthEff = (c) => (isFit(c.key) ? null : fitW ? fitW.w[c.key] : widthOf(c))
  const wrapCol = (c) => (longPicked ? longPicked === 'wrap' && (c.align !== 'right' || !!c.wrap)
    : !!c.wrap || (eff.longText === 'wrap' && c.align !== 'right'))
  const fitRows = useMemo(() => {
    if (!fitting || !windowed) return []
    const inView = new Set(shown.slice(first, last))
    const pick = new Set()
    fitting.forEach(k => {
      const c = byKey[k]
      if (!c) return
      let best = null, bl = -1
      for (const r of rows) {
        const v = valOf(c, r)
        const l = v == null ? 0 : String(v).length
        if (l > bl) { bl = l; best = r }
      }
      if (best && !inView.has(best)) pick.add(best)
    })
    return [...pick]
  }, [fitting, windowed, rows, shown, first, last, byKey, valOf])
  useLayoutEffect(() => {
    if (!fitting) return
    const tr = headRef.current
    const n = {}
    if (tr) {
      ;[...tr.children].forEach((th, i) => {
        const c = visible[i]
        if (c && fitting.includes(c.key)) {
          // the measured width is the cell values' (a wrapped header adds nothing); a wrapped header's
          // longest word is kept whole only up to HEAD_WORD_MAX, so a short header word never splits
          let head = 0
          if (headWrap && !c.head && typeof c.label === 'string') {
            const cs = getComputedStyle(th)
            const word = Math.max(0, ...c.label.split(/\s+/).map(x => textWidth(x, cs.font)))
            head = Math.min(word, HEAD_WORD_MAX) + (parseFloat(cs.paddingLeft) || 0) + (parseFloat(cs.paddingRight) || 0)
          }
          n[c.key] = Math.min(wrapCol(c) ? FIT_WRAP_MAX : FIT_MAX, Math.max(FIT_MIN, Math.ceil(Math.max(th.getBoundingClientRect().width, head)) + 1))
        }
      })
    }
    fitting.forEach(k => { if (n[k] == null) n[k] = byKey[k]?.w ?? 80 })   // not on screen: never asked again
    setAutoW(w => ({ ...w, ...n }))
    setFitting(null)
  }, [fitting])   // eslint-disable-line react-hooks/exhaustive-deps
  // other rows from the page (another run, another Rows choice) → fit them again; the table's
  // own filters and search keep the widths
  const n0 = rows.length
  const dataSig = n0 ? `${n0}|${rowKey(rows[0], 0)}|${rowKey(rows[n0 - 1], n0 - 1)}` : '0'
  const sigRef = useRef(dataSig)
  useLayoutEffect(() => {
    if (sigRef.current === dataSig) return
    sigRef.current = dataSig
    setAutoW({})
  }, [dataSig])
  // a change of number format, text size or Fit to screen changes how wide the cells are → fit again
  const lookSig = `${eff.numbers}|${eff.text}|${fitOn}`
  const lookRef = useRef(lookSig)
  useLayoutEffect(() => {
    if (lookRef.current === lookSig) return
    lookRef.current = lookSig
    setAutoW({})
  }, [lookSig])
  // every shown column with no width of its own (the user's, the page's c.w) is fitted to the data;
  // under Fit to screen every shown column is measured (in the compact look)
  useLayoutEffect(() => {
    if (fitting) return
    const need = visible.filter(c => autoW[c.key] == null && (fitOn || (widths[c.key] == null && c.w == null))).map(c => c.key)
    if (need.length) setFitting(need)
  })

  // Esc closes the top layer only: a popup, then full screen (before a detail window behind)
  useEffect(() => {
    if (!(pop || picker || disp || exp || full || viewsPop)) return undefined
    const k = (e) => {
      if (e.key !== 'Escape') return
      e.stopImmediatePropagation()   // the detail window behind listens for Esc on window too
      if (pop) setPop(null); else if (picker) setPicker(null); else if (disp) setDisp(null); else if (exp) setExp(false)
      else if (viewsPop) setViewsPop(null); else setFull(false)
    }
    window.addEventListener('keydown', k, true)
    return () => window.removeEventListener('keydown', k, true)
  }, [pop, picker, disp, exp, full, viewsPop])

  const onSort = (k) => setSort(s => (!s || s.key !== k ? { key: k, dir: 'asc' } : s.dir === 'asc' ? { key: k, dir: 'desc' } : null))
  const startResize = (e, k) => {
    e.preventDefault(); e.stopPropagation()
    const th = e.currentTarget.parentElement
    if (fitW) { setWidths(w => ({ ...w, ...fitW.w })); setDisplay({ width: 'content' }, 'table') }   // dragging takes over from Fit to screen (this table)
    drag.current = { k, x: e.clientX, w: th.getBoundingClientRect().width }
    const move = (ev) => {
      const d = drag.current; if (!d) return
      setWidths(w => ({ ...w, [d.k]: Math.max(36, Math.round(d.w + ev.clientX - d.x)) }))
    }
    const up = () => { drag.current = null; window.removeEventListener('mousemove', move); window.removeEventListener('mouseup', up) }
    window.addEventListener('mousemove', move); window.addEventListener('mouseup', up)
  }
  const drop = (o, ks) => { const n = { ...o }; ks.forEach(k => { delete n[k] }); return n }
  // fit again to the content: the user's widths of these columns go, the page's c.w too
  const fitNow = (ks) => { if (fitOn) setDisplay({ width: 'content' }, 'table'); setWidths(w => drop(w, ks)); setFitting(ks) }
  // switching fits the columns again in the look it switches to (compact / normal) — see lookSig
  // the toolbar button is for this table (Display › Width sets it for all tables)
  const toggleFit = () => setDisplay({ width: fitOn ? 'content' : 'fit' }, 'table')
  const autofitOne = (e, k) => { e.stopPropagation(); fitNow([k]) }
  const dropOn = (k) => {
    if (movingBand.current) { dropBandOn(blocks.findIndex(b => b.cols.includes(k))); return }   // a group dropped on a column
    const from = moving.current; moving.current = null
    if (!from || from === k || k === fullOrder[0]) return
    if (bands && bandOfKey(from) !== bandOfKey(k)) setColBand(from, bandOfKey(k) || '')   // dropped on another group's column: it joins that group
    const n = fullOrder.filter(x => x !== from)
    n.splice(n.indexOf(k), 0, from)
    setOrder(n)
  }
  const activeKeys = Object.entries(filters).filter(([k, f]) => byKey[k] && filterActive(f)).map(([k]) => k)
  const activeCount = activeKeys.length
  const hiddenCount = hidden.filter(k => allKeys.includes(k)).length
  const clearAll = () => { setFilters({}); setQ(''); if (search == null) setOwnQApplied('') }
  // Reset = back to the default (the admin's, else the built-in look); filters and search cleared
  const resetLayout = () => { clearAll(); backToDefault() }
  // group edit (Columns): move a column to another group / out of its group / into a new group; rename; ungroup
  async function setColBand(k, bk) {
    let to = bk || ''
    if (to === '__new') {
      const name = (await promptDialog({ title: 'New column group', input: { label: 'Group name' }, confirmLabel: 'Add group' }) || '').trim()
      if (!name) return
      to = `u_${Date.now().toString(36)}`
      setUserBands(u => [...u, { key: to, label: name.toUpperCase() }])
      // the new group sits where the column was: right after its old group (first when it had none)
      const from = bandOfKey(k)
      const n = [...effBands]
      n.splice(from ? n.indexOf(from) + 1 : 0, 0, to)
      setBandOrder(n)
    }
    const orig = columnsIn.find(c => c.key === k)?.band || ''
    setBandMap(m => { const n = { ...m }; if (to === orig) delete n[k]; else n[k] = to; return n })
  }
  const renameBand = async (bk) => {
    const b = (bands || []).find(x => x.key === bk)
    const name = (await promptDialog({ title: 'Rename the column group', input: { label: 'Group name', defaultValue: b?.label || '' }, confirmLabel: 'Rename' }) || '').trim()
    if (name) setBandNames(n => ({ ...n, [bk]: name }))
  }
  const ungroupBand = (bk) => {
    const ks = columns.filter(c => c.band === bk).map(c => c.key)
    setBandMap(m => { const n = { ...m }; ks.forEach(k => { n[k] = '' }); return n })
    setUserBands(u => u.filter(x => x.key !== bk))
  }
  const csv = (which, original = false) => {
    setExp(false)
    const cols = visible.filter(c => !c.noexport).map(c => (original && c.renamed ? { ...c, label: c.defaultLabel } : c))
    exportCsv(`${csvName}_${stamp()}`, cols, which === 'all' ? rows : shown, (c, r) => valOf(c, r))
  }
  const anyRenamed = visible.some(c => c.renamed)
  const btn = 'flex items-center gap-1 px-2 py-1 text-xs border border-gray-300 rounded hover:bg-gray-50'
  // the app stylesheet sets main td padding with !important (globals.css), so Rows must too; Compact = the app's 3 px
  const py = { compact: '', normal: '!py-2', comfortable: '!py-3' }[eff.rows] || ''
  const textKey = eff.text   // the user's Text choice always (Fit to screen tightens padding only — it turned M into S, so S and M looked the same)
  const tdText = TD_TEXT[textKey] || TD_TEXT.M
  const thText = TH_TEXT[textKey] || TH_TEXT.M
  const grid = eff.lines === 'grid' ? 'border-r border-gray-100' : ''
  const padX = fitOn ? 'px-1' : 'px-2'                  // Fit to screen: tight padding

  return (
    <GhCtx.Provider value={ctxValue}>
    <div ref={rootRef} className={full ? 'fixed inset-0 z-[60] bg-white flex flex-col' : 'bg-white border border-gray-200 rounded-lg'}>
      <div className="flex flex-wrap items-center gap-2 px-3 py-2 border-b border-gray-100">
        <div className="relative">
          <Search size={13} className="absolute left-2 top-2 text-gray-400" />
          <input value={q} onChange={e => setQ(e.target.value)} placeholder={slim ? 'Search' : 'Search all columns (a, b = or)'} aria-label="Search all columns"
            className={`pl-7 pr-6 py-1 text-xs border border-gray-300 rounded ${slim ? 'w-40' : 'w-56'} max-w-full focus:outline-none focus:border-indigo-400`} />
          {q && <button onClick={() => setQ('')} aria-label="Clear search" className="absolute right-1.5 top-1.5"><X size={12} className="text-gray-400" /></button>}
        </div>
        <span className="text-xs text-gray-500">
          {server
            ? <>{shown.length.toLocaleString('en-IN')} of {(server.total ?? rows.length).toLocaleString('en-IN')} rows{server.total > shown.length ? ' (first part — filters, search and sort cover all)' : ''}</>
            : <>{shown.length.toLocaleString('en-IN')} of {rows.length.toLocaleString('en-IN')} rows</>}
        </span>
        {activeCount > 0 && (
          <button onClick={() => setFilters({})} className="text-xs text-indigo-600 hover:underline">Clear {activeCount} filter{activeCount > 1 ? 's' : ''}</button>
        )}
        {typeof toolbar === 'function' ? toolbar(shown) : toolbar}
        {(own || hasDefault) && (
          <span className={`inline-flex items-center gap-1 px-1.5 py-0.5 rounded text-[10px] border ${own ? 'bg-amber-50 text-amber-800 border-amber-200' : 'bg-sky-50 text-sky-700 border-sky-200'}`}
            title={activeView ? `The named view “${activeView.name}”${view.shared ? ' (for everyone, set by an admin)' : ''}${viewChanged ? ' — changed since you picked it (Views › Update to keep the change in it)' : ''}`
              : own ? 'This table shows your own view (saved for you on the server — any PC)' : `The default view set by an admin${tp.defaults[tid]?.updated_by ? ` (${tp.defaults[tid].updated_by})` : ''}`}>
            {activeView ? <Bookmark size={10} /> : own ? <User size={10} /> : <Users size={10} />}
            {activeView ? <>View: <b className="font-semibold">{activeView.name}</b>{viewChanged && <span className="text-amber-600">· changed</span>}</> : own ? 'Your view' : 'Default view'}
            {own && <button onClick={backToDefault} className="underline hover:no-underline ml-0.5" title={hasDefault ? 'Show the default view set by the admin' : 'Show the built-in view'}>Back to default</button>}
            {own && isAdmin && <button onClick={saveForEveryone} className="underline hover:no-underline ml-1" title="Make this layout the default every user sees">Save for everyone</button>}
          </span>
        )}
        <div className="flex-1" />
        {!slim && (
          <button onClick={openViews} aria-expanded={!!viewsPop}
            title="Named views: keep this table's layout under a name and switch between your views (admins can publish one for everyone)"
            className={`${btn} ${activeView ? '!border-indigo-300 text-indigo-700' : ''}`}>
            <Bookmark size={12} /> Views{views.mine.length + views.shared.length ? ` (${views.mine.length + views.shared.length})` : ''} ▾
          </button>
        )}
        {slim && (
          <div className="relative">
            <button onClick={e => { const b = e.currentTarget.getBoundingClientRect(); setMenu(m => (m ? null : { x: b.left, y: b.bottom })) }}
              aria-expanded={!!menu} title="Views, Columns, Display, Autofit, Full screen, CSV, Reset" className={btn}>
              <MoreHorizontal size={12} /> Table ▾
            </button>
            {menu && (
              <>
                <div onClick={() => setMenu(null)} className="fixed inset-0 z-[65]" />
                <div role="menu" className="absolute right-0 top-full mt-1 z-[66] w-56 bg-white border border-gray-200 rounded-lg shadow-xl p-1 text-xs">
                  {[
                    [<Bookmark key="i" size={12} />, `Views${views.mine.length + views.shared.length ? ` (${views.mine.length + views.shared.length})` : ''}…`, () => setViewsPop({ pos: { x: menu.x, y: menu.y } })],
                    [<Columns3 key="i" size={12} />, `Columns${hiddenCount ? ` (${hiddenCount} hidden)` : ''}`, () => setPicker({ pos: { x: menu.x, y: menu.y } })],
                    [<SlidersHorizontal key="i" size={12} />, 'Display', () => setDisp({ pos: { x: menu.x, y: menu.y } })],
                    [<Maximize2 key="i" size={12} />, 'Autofit', () => fitNow(visible.map(c => c.key))],
                    [<MoveHorizontal key="i" size={12} />, fitOn ? 'Fit content (leave Fit to screen)' : 'Fit to screen', toggleFit],
                    [isFull ? <Minimize2 key="i" size={12} /> : <Expand key="i" size={12} />, isFull ? 'Exit full screen' : 'Full screen', toggleFull],
                    ...(csvName && canExport ? [
                      [<Download key="i" size={12} />, `CSV · rows shown (${shown.length.toLocaleString('en-IN')})`, () => csv('shown')],
                      [<Download key="i" size={12} />, `CSV · all rows (${rows.length.toLocaleString('en-IN')})`, () => csv('all')],
                    ] : []),
                    [<RotateCcw key="i" size={12} />, 'Reset', resetLayout],
                  ].map(([icon, text, fn]) => (
                    <button key={text} role="menuitem" onClick={() => { setMenu(null); fn() }}
                      className="flex items-center gap-1.5 w-full text-left px-2 py-1.5 rounded hover:bg-gray-50">{icon} {text}</button>
                  ))}
                </div>
              </>
            )}
          </div>
        )}
        {!slim && <>
        <button onClick={e => { const b = e.currentTarget.getBoundingClientRect(); setPicker({ pos: { x: b.left, y: b.bottom } }) }}
          title="Show / hide, find and move columns" className={btn}>
          <Columns3 size={12} /> Columns{hiddenCount ? ` (${hiddenCount} hidden)` : ''}
        </button>
        <button onClick={e => { const b = e.currentTarget.getBoundingClientRect(); setDisp({ pos: { x: b.left, y: b.bottom } }) }}
          title="Rows, text, numbers, headers, long text, freeze, zebra, lines, height" className={btn}>
          <SlidersHorizontal size={12} /> Display
        </button>
        <button onClick={() => fitNow(visible.map(c => c.key))} title={`Columns fit their content by themselves when the data loads. Autofit fits every shown column again, widths you dragged too (up to ${FIT_MAX} px; wrapped long text ${FIT_WRAP_MAX} px). Double-click a header edge for one column; drag it to set your own width.`} className={btn}>
          <Maximize2 size={12} /> Autofit
        </button>
        <button onClick={toggleFit} aria-pressed={fitOn}
          title={fitOn ? (fitW?.over ? `Fit to screen is on, but ${visible.length} columns are too many to read on one screen: still a sideways scroll — hide some in Columns. Click to go back to normal widths.` : 'Fit to screen is on: every shown column on the screen. Click to go back to normal widths.') : 'Compact the table and fit its shown columns to the screen width (cut text ends in …, full text on hover)'}
          className={`${btn} ${fitOn ? '!bg-indigo-50 !border-indigo-300 text-indigo-700' : ''}`}>
          <MoveHorizontal size={12} /> Fit to screen
        </button>
        <button onClick={toggleFull} title={isFull ? 'Back to the page (Esc)' : host ? 'Full screen — this table and what opens from it (its drill)' : 'Full screen'} className={btn}>
          {isFull ? <Minimize2 size={12} /> : <Expand size={12} />} {isFull ? 'Exit full screen' : 'Full screen'}
        </button>
        {csvName && canExport && (
          <div className="relative">
            <button onClick={() => setExp(x => !x)} aria-expanded={exp} className={btn}><Download size={12} /> Export ▾</button>
            {exp && (
              <>
                <div onClick={() => setExp(false)} className="fixed inset-0 z-[65]" />
                <div role="menu" className="absolute right-0 top-full mt-1 z-[66] w-56 bg-white border border-gray-200 rounded-lg shadow-xl p-1 text-xs">
                  <button role="menuitem" onClick={() => csv('shown')} className="block w-full text-left px-2 py-1.5 rounded hover:bg-gray-50">CSV · rows shown ({shown.length.toLocaleString('en-IN')})</button>
                  <button role="menuitem" onClick={() => csv('all')} className="block w-full text-left px-2 py-1.5 rounded hover:bg-gray-50">CSV · all rows ({rows.length.toLocaleString('en-IN')})</button>
                  {anyRenamed && <button role="menuitem" onClick={() => csv('shown', true)} className="block w-full text-left px-2 py-1.5 rounded hover:bg-gray-50">CSV · rows shown, default header names</button>}
                  {(exportExtra || []).map(x => (
                    <button key={x.label} role="menuitem" title={x.title} onClick={() => { setExp(false); x.onClick() }}
                      className="block w-full text-left px-2 py-1.5 rounded hover:bg-gray-50">{x.label}</button>))}
                  <div className="px-2 pt-1 text-[10px] text-gray-400">CSV: shown columns in your order, exact figures; the file name carries the date and time.{anyRenamed ? ' Headers carry their shown names unless you pick the default names.' : ''}{(exportExtra || []).map(x => x.note).filter(Boolean).map(t => ` ${t}`).join('')}</div>
                </div>
              </>
            )}
          </div>
        )}
        <button onClick={resetLayout} title="Columns, widths, sort, filters, search and Display back to the page default" className={btn}>
          <RotateCcw size={12} /> Reset
        </button>
        </>}
      </div>
      {isAdmin && (changed && own || allChanged) && (
        <div className="flex flex-wrap items-center gap-2 px-3 py-1.5 border-b border-indigo-100 bg-indigo-50 text-[11px] text-indigo-900">
          <Users size={12} />
          {allChanged ? 'You changed Display for all tables.' : 'You changed this table’s layout.'} Apply it to
          <button onClick={allChanged ? saveAllForEveryone : saveForEveryone} className="px-2 py-0.5 rounded bg-indigo-600 text-white hover:bg-indigo-700">Everyone (default view)</button>
          <button onClick={() => (allChanged ? setAllChanged(false) : setChanged(false))} className="px-2 py-0.5 rounded border border-indigo-300 bg-white hover:bg-indigo-100">Only me</button>
          <span className="text-indigo-700/70">Everyone: every user sees it unless they set their own view. Only me: kept as your view.</span>
        </div>
      )}
      {(activeCount > 0 || qApplied.trim()) && (
        <div className="flex flex-wrap items-center gap-1.5 px-3 py-1.5 border-b border-gray-100">
          {qApplied.trim() && (
            <span className="inline-flex items-center gap-1 pl-2 pr-1 py-0.5 rounded-full bg-indigo-50 text-indigo-700 text-[11px]">
              Search: {qApplied.trim()}
              <button onClick={() => { setQ(''); if (search == null) setOwnQApplied('') }} aria-label="Remove the search" className="hover:bg-indigo-100 rounded-full p-0.5"><X size={10} /></button>
            </span>
          )}
          {activeKeys.map(k => (
            <span key={k} className="inline-flex items-center gap-1 pl-2 pr-1 py-0.5 rounded-full bg-indigo-50 text-indigo-700 text-[11px]">
              {byKey[k].label}: {fSummary(filters[k])}
              <button onClick={() => setFilters(s => { const n = { ...s }; delete n[k]; return n })} aria-label={`Remove the ${byKey[k].label} filter`} className="hover:bg-indigo-100 rounded-full p-0.5"><X size={10} /></button>
            </span>
          ))}
        </div>
      )}
      <div ref={scrollRef} onScroll={windowed ? onScroll : undefined} className={`overflow-auto ${full ? 'flex-1 min-h-0' : ''}`}
        style={full ? undefined : { maxHeight: eff.height === 'fill' ? 'calc(100vh - 150px)' : maxHeight }}>
        {/* while columns are measured (autofit) the table is NOT stretched to the box: a stretched
            column measured + 1 px made a narrow table a few px wider than its box (last figure cut) */}
        <table data-hn-own="" className={`border-collapse ${fixedFit ? '' : fitting ? 'w-max' : 'w-max min-w-full'}`} style={fixedFit ? { tableLayout: 'fixed', width: fitW.sum } : undefined}>
          {fixedFit && <colgroup>{visible.map(c => <col key={c.key} style={{ width: fitW.w[c.key] }} />)}</colgroup>}
          <thead className="sticky top-0 z-10 bg-slate-50">
            {bandRuns && (
              <tr>
                {bandRuns.map(({ b, n, i }) => {
                  const bi = b ? blockAt(b.key) : -1
                  const canL = bi > 1, canR = bi > 0 && bi < blocks.length - 1
                  const movable = b && (canL || canR)
                  return (
                    <th key={i} colSpan={n} style={frozen(i) || undefined}
                      onMouseEnter={b ? (e) => tipRef.current?.show([['Group', b.label], ...(b.tip ? [['What', b.tip]] : []), ['Columns', `${n} shown`],
                        ...(movable ? [['Move', 'Drag this header (or use ‹ ›) to move the whole group']] : [])], e.currentTarget.getBoundingClientRect()) : undefined}
                      onMouseLeave={b ? () => tipRef.current?.hide() : undefined}
                      draggable={!!movable}
                      onDragStart={movable ? (e) => { movingBand.current = b.key; moving.current = null; e.dataTransfer.effectAllowed = 'move' } : undefined}
                      onDragOver={b ? (e) => { if (movingBand.current && movingBand.current !== b.key) e.preventDefault() } : undefined}
                      onDrop={b ? () => dropBand(b.key) : undefined}
                      className={`group px-2 py-0.5 ${thText} font-bold tracking-wide whitespace-nowrap text-left border-b border-gray-200 ${b ? b.head : ''} ${movable ? 'cursor-move' : ''} ${bandLine(i)} ${i < freeze ? `z-20 ${b ? '' : 'bg-slate-50'} ${frozenEdge(i + n - 1)}` : ''}`}>
                      {b ? (
                        // width 0 + min-width 100%: the group's label never widens its columns; a label
                        // longer than them ends in … (full text on hover)
                        <div className="overflow-hidden text-ellipsis whitespace-nowrap" style={{ width: 0, minWidth: '100%' }}>
                          {movable && <button onClick={() => moveBand(b.key, -1)} disabled={!canL} aria-label={`Move the ${b.label} group left`}
                            className="px-0.5 mr-1 rounded opacity-40 group-hover:opacity-100 hover:bg-white/60 disabled:!opacity-0">‹</button>}
                          {b.label} · {n}
                          {movable && <button onClick={() => moveBand(b.key, 1)} disabled={!canR} aria-label={`Move the ${b.label} group right`}
                            className="px-0.5 ml-1 rounded opacity-40 group-hover:opacity-100 hover:bg-white/60 disabled:!opacity-0">›</button>}
                        </div>
                      ) : ''}
                    </th>
                  )
                })}
              </tr>
            )}
            <tr ref={headRef}>
              {visible.map((c, i) => {
                const w = widthEff(c)
                const fit = isFit(c.key)
                const on = filterActive(filters[c.key])
                const b = bandOfCol(i)
                const sortIcon = sort?.key === c.key && (sort.dir === 'asc' ? <ChevronUp size={11} /> : <ChevronDown size={11} />)
                const filterBtn = !c.nofilter && (
                  <button onClick={e => { e.stopPropagation(); const r = e.currentTarget.getBoundingClientRect(); setPop({ key: c.key, pos: { x: r.left, y: r.bottom } }) }}
                    aria-label={`Filter ${c.label}`} className={`ml-1 align-middle ${on ? 'text-indigo-600' : 'text-gray-300 hover:text-gray-500'}`}>
                    <Filter size={10} />
                  </button>
                )
                // a renamed header's hover: the name applied, the page's default and the internal name, then the column's own tip
                // (user 2026-11-30: "changed name show me everywhere as hover or tooltips as applied and add internal also")
                const tip = c.named ? [...nameRows(c.shownName, c.defaultLabel, c.key, c.renamed), ...tipRows(c.tip)] : c.tip
                const editing = editKey === c.key
                const lab = (
                  <>
                    {c.label}
                    {c.renamed && isAdmin && <span className="inline-block w-1.5 h-1.5 rounded-full bg-indigo-500 ml-1 align-middle" aria-label="renamed" />}
                  </>
                )
                return (
                  <th key={c.key}
                    onMouseEnter={tip && !editing ? (e) => tipRef.current?.show(tip, e.currentTarget.getBoundingClientRect(), c.label) : undefined}
                    onMouseLeave={tip ? () => tipRef.current?.hide() : undefined}
                    onDoubleClick={isAdmin && !editing ? () => headDbl(c) : undefined}
                    onContextMenu={isAdmin && !c.head ? (e) => { e.preventDefault(); tipRef.current?.hide(); setHeadMenu({ key: c.key, x: e.clientX, y: e.clientY }) } : undefined}
                    aria-sort={sort?.key === c.key ? (sort.dir === 'asc' ? 'ascending' : 'descending') : 'none'}
                    draggable={i > 0 && !editing}
                    onDragStart={() => { tipRef.current?.hide(); moving.current = c.key; movingBand.current = null }}
                    onDragOver={e => { if (moving.current || (movingBand.current && i > 0)) e.preventDefault() }}
                    onDrop={() => dropOn(c.key)}
                    style={{ ...(w ? { width: w, minWidth: w, maxWidth: w } : headWrap && !fit ? { minWidth: headerMin } : {}), ...(frozen(i) || {}) }}
                    className={`relative ${padX} py-1.5 border-b border-gray-200 font-semibold text-gray-600 select-none ${thText} ${headWrap ? 'align-bottom' : 'whitespace-nowrap'} ${c.align === 'right' ? 'text-right' : 'text-left'} ${frozen(i) ? 'z-20 bg-slate-50' : ''} ${frozenEdge(i)} ${i > 0 ? 'cursor-move' : ''} ${b ? b.th : ''} ${bandLine(i)} ${grid}`}>
                    {c.head ? c.head : editing ? (
                      <input autoFocus defaultValue={names[c.key] || ''} placeholder={c.defaultLabel} maxLength={60}
                        aria-label={`New name for ${c.defaultLabel}`} onClick={e => e.stopPropagation()} onMouseDown={e => e.stopPropagation()}
                        onFocus={e => e.currentTarget.select()}
                        onKeyDown={e => {
                          if (e.key === 'Enter') { e.preventDefault(); const v = e.currentTarget.value; setEditKey(null); saveColName(c, v) }
                          if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); setEditKey(null) }
                        }}
                        onBlur={e => { if (editKey === c.key) { const v = e.currentTarget.value; setEditKey(null); saveColName(c, v) } }}
                        className="w-full min-w-[80px] px-1 py-0.5 text-xs font-normal normal-case border border-indigo-400 rounded focus:outline-none" />
                    ) : headWrap ? (
                      // width 0 + min-width 100%: the text adds nothing to the column's width, so the
                      // cell values size the column (user, 2026-11-10: "auto fit based on cells values length
                      // not header") and the header wraps in it — a long word breaks too (overflow-wrap
                      // anywhere); Autofit only keeps a short header word whole (HEAD_WORD_MAX, see fitting)
                      <div className="cursor-pointer leading-tight [overflow-wrap:anywhere]" onClick={() => headClick(c.key)}
                        style={{ width: 0, minWidth: '100%' }}>
                        {lab}{sortIcon && <span className="inline-block align-middle ml-0.5">{sortIcon}</span>}{filterBtn}
                      </div>
                    ) : (
                      <>
                        <span className="inline-flex items-center gap-1 cursor-pointer" onClick={() => headClick(c.key)}>
                          {lab}
                          {sortIcon}
                        </span>
                        {filterBtn}
                      </>
                    )}
                    <span onMouseDown={e => startResize(e, c.key)} onDoubleClick={e => autofitOne(e, c.key)}
                      draggable={false} onDragStart={e => e.preventDefault()}
                      title="Drag to resize · double-click to autofit"
                      className="absolute right-0 top-0 h-full w-1.5 cursor-col-resize hover:bg-indigo-200" />
                  </th>
                )
              })}
            </tr>
            {totalsRow && (() => {
              const f = totalsRow
              return (
                <tr>
                  {visible.map((c, i) => (
                    <th key={c.key} title={i === 0 ? (server ? `Total of all ${(server.total ?? shown.length).toLocaleString('en-IN')} rows that pass (worked out on the server)` : `Total of the ${shown.length.toLocaleString('en-IN')} rows shown`) : undefined} style={frozen(i) || undefined}
                      className={`${padX} py-1 border-b-2 border-gray-300 bg-indigo-50 font-semibold text-gray-900 whitespace-nowrap !normal-case !tracking-normal ${fixedFit ? 'overflow-hidden text-ellipsis' : ''} ${tdText} ${c.align === 'right' ? 'text-right tabular-nums' : 'text-left'} ${frozen(i) ? 'z-20' : ''} ${frozenEdge(i)} ${bandLine(i)} ${grid}`}>
                      {i === 0 ? (f[c.key] != null ? totalCell(f[c.key]) : `TOTAL · ${(server?.total ?? shown.length).toLocaleString('en-IN')}`) : totalCell(f[c.key])}
                    </th>
                  ))}
                </tr>
              )
            })()}
          </thead>
          <tbody ref={bodyRef}>
            {windowed && first > 0 && (
              <tr aria-hidden="true"><td colSpan={visible.length} style={{ height: first * rowH, padding: 0, border: 0 }} /></tr>
            )}
            {[...shown.slice(first, last).map((r, j) => [r, first + j, false]), ...fitRows.map((r, j) => [r, -1 - j, true])].map(([r, ri, measure]) => {
              // a row the page colours keeps its colour (frozen cells inherit it); else white / zebra
              // (by row number: the spacer row would flip :nth-child)
              const rc = rowClass ? rowClass(r) : ''
              const bg = /(^|\s)bg-/.test(rc) ? '' : eff.zebra && ri % 2 === 1 ? 'bg-slate-50' : 'bg-white'
              const rk = measure ? `fit-${ri}` : rowKey(r, ri)
              return (
              // measure: a row out of view drawn unseen for one Autofit measure (never painted)
              <tr key={rk} data-rk={measure ? undefined : rk} style={measure ? { visibility: 'hidden' } : undefined}
                onClick={onRowClick && !measure ? () => onRowClick(r) : undefined}
                className={`${onRowClick ? 'cursor-pointer' : ''} ${bg} hover:bg-gray-50 ${rc}`}>
                {visible.map((c, i) => {
                  const w = widthEff(c)
                  const v = valOf(c, r)
                  // while Autofit measures a column, its text stays on one line
                  const wrap = !isFit(c.key) && wrapCol(c)
                  // a long-text column wraps inside a sensible width when it has none of its own
                  const wrapW = wrap && !w && !c.wrap ? { minWidth: 120, maxWidth: 320 } : null
                  // a cut value shows whole on hover; under Fit to screen a page-drawn text cell (a chip) too
                  const cut = w && !wrap && !isBlank(v) && (!c.render || (fixedFit && c.align !== 'right' && typeof v !== 'object'))
                  return (
                    <td key={c.key} title={cut ? String(v) : undefined}
                      style={{ ...(w ? { width: w, minWidth: w, maxWidth: w } : wrapW || {}), ...(frozen(i) ? { ...frozen(i), background: 'inherit' } : {}) }}
                      className={`${padX} ${py} ${tdText} border-b border-gray-100 align-top ${c.align === 'right' ? 'text-right tabular-nums' : ''} ${wrap ? 'whitespace-normal' : 'whitespace-nowrap'} ${w && !wrap ? 'overflow-hidden text-ellipsis' : ''} ${frozen(i) ? 'z-[1] font-medium' : ''} ${frozenEdge(i)} ${bandLine(i)} ${grid} ${c.cls || ''}`}>
                      {c.render ? (c.align === 'right' && eff.numbers !== 'full' ? figify(c.render(r)) : c.render(r))
                        : c.align === 'right' ? <Fig v={v} />
                          : fmt(v)}
                    </td>
                  )
                })}
              </tr>
              )
            })}
            {windowed && last < shown.length && (
              <tr aria-hidden="true"><td colSpan={visible.length} style={{ height: (shown.length - last) * rowH, padding: 0, border: 0 }} /></tr>
            )}
            {!shown.length && (
              <tr><td colSpan={visible.length} className="px-3 py-6 text-center text-gray-400">
                {activeCount || qApplied.trim()
                  ? <>No rows match these filters. <button onClick={clearAll} className="text-indigo-600 hover:underline">Clear filters</button></>
                  : emptyText}
              </td></tr>
            )}
          </tbody>
        </table>
      </div>
      <TipLayer ref={tipRef} />
      {pop && (
        <ColumnFilterPopover
          label={byKey[pop.key]?.label}
          values={popValues?.values || []}
          counts={popValues?.counts}
          narrowed={popNarrowed}
          note={popValues?.note}
          value={filters[pop.key]}
          numeric={byKey[pop.key]?.align === 'right'}
          extended
          onChange={f => setFilters(s => ({ ...s, [pop.key]: f }))}
          onClose={() => setPop(null)}
          pos={pop.pos}
        />
      )}
      {picker && (
        <ColumnPicker all={columns} order={fullOrder} hidden={hidden} setOrder={setOrder} setHidden={setHiddenSafe}
          setColBand={setColBand} renameBand={renameBand} ungroupBand={ungroupBand}
          onClose={() => setPicker(null)} pos={picker.pos} bands={bands} blocks={blocks} moveBlock={moveBlock}
          bandOf={bands ? bandOfKey : null} onReset={() => { setHidden([]); setOrder(columns.map(c => c.key)); setBandOrder([]) }}
          onRenameCol={isAdmin ? (c) => { setPicker(null); renameByDialog(c) } : undefined}
          onResetCol={isAdmin ? (c) => saveColName(c, '') : undefined} />
      )}
      {disp && <DisplayPanel eff={eff} own={ownDisplay} set={setDisplay} onClose={() => setDisp(null)} pos={disp.pos}
        admin={isAdmin} headerMode={headerMode} setHeaderMode={(v) => setGlobalDisplay({ headerNames: v === 'default' ? 'default' : null })} />}
      {headMenu && byKey[headMenu.key] && (() => {
        const c = byKey[headMenu.key]
        return (
          <>
            <div onClick={() => setHeadMenu(null)} onContextMenu={(e) => { e.preventDefault(); setHeadMenu(null) }} className="fixed inset-0 z-[65]" />
            <div role="menu" style={{ left: Math.min(headMenu.x, window.innerWidth - 250), top: Math.min(headMenu.y + 4, window.innerHeight - 160) }}
              className="fixed z-[66] w-60 bg-white border border-gray-200 rounded-lg shadow-xl p-1 text-xs">
              <div className="px-2 py-1 text-[10px] text-gray-400 truncate">{c.label}{c.named ? ` · default ${c.defaultLabel}` : ''} · internal {c.key}</div>
              <button role="menuitem" onClick={() => { setHeadMenu(null); setEditKey(c.key) }} className="flex items-center gap-1.5 w-full text-left px-2 py-1.5 rounded hover:bg-gray-50"><Pencil size={12} /> Rename header…</button>
              {c.named && <button role="menuitem" onClick={() => { setHeadMenu(null); saveColName(c, '') }} className="flex items-center gap-1.5 w-full text-left px-2 py-1.5 rounded hover:bg-gray-50"><RotateCcw size={12} /> Back to the default name</button>}
              <a role="menuitem" href={`/settings?tab=headerNames&q=${encodeURIComponent(tid)}`} className="flex items-center gap-1.5 w-full text-left px-2 py-1.5 rounded hover:bg-gray-50 text-gray-700"><BookOpen size={12} /> Header names directory</a>
              <div className="px-2 pt-1 text-[10px] text-gray-400">Admins: the name shows for every user. Double-click a header to rename it too.</div>
            </div>
          </>
        )
      })()}
      {viewsPop && (
        <ViewsPanel pos={viewsPop.pos} onClose={() => setViewsPop(null)} views={views} active={activeView ? view : null} changed={viewChanged}
          admin={isAdmin} hasDefault={hasDefault} onPick={pickView} onDefault={() => { setViewsPop(null); backToDefault() }}
          onSaveAs={() => saveAsView(false)} onUpdate={updateView} onPublish={() => saveAsView(true)} onDelete={removeView} />
      )}
    </div>
    </GhCtx.Provider>
  )
}

// active: the tile is the filter in use (ringed)
export function Kpi({ label, value, sub, tone = 'text-gray-900', onClick, tip, active }) {
  const inner = (<>
    <div className="text-[11px] text-gray-500">{label}</div>
    <div className={`text-xl font-bold ${tone}`}>{value}</div>
    {sub && <div className="text-[11px] text-gray-400">{sub}</div>}
  </>)
  // a tile that opens nothing is plain, not a hover button (Table Standard 7.7; 2026-11-30 FA & CONS review)
  if (!onClick) {
    return <div title={tip} className="text-left bg-white border border-gray-200 rounded-lg px-3 py-2 min-w-[140px]">{inner}</div>
  }
  return (
    <button onClick={onClick} title={tip}
      className={`text-left bg-white border rounded-lg px-3 py-2 hover:border-indigo-300 hover:shadow-sm transition min-w-[140px] ${active ? 'border-indigo-400 ring-1 ring-indigo-200' : 'border-gray-200'}`}>
      {inner}
    </button>
  )
}
