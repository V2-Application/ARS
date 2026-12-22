/**
 * Table views kept on the server, per user and as an admin default (backend services/ui_prefs.py).
 * User, 2026-11-19: "only admin user can set default layout … display setting and column hide / show
 * as others can set user based; if not set by user self then default"; "admin user if changes in table
 * format then ask for implement this in global or self".
 *
 *   defaults[tableId] = { prefs, label, page, updated_by, updated_at }   set by an admin, every user sees it
 *   mine[tableId]     = prefs                                            the user's own view (any PC / browser)
 *   tableId '*'       = Display for all tables (key by key: own keys over the default's)
 *   other tableIds    = one table's layout (GhTable: hidden, order, widths, groups, sort, its own Display)
 *   views[tableId]    = { name: { prefs, by, at } }   the user's named views (user, 2026-11-27: "view format
 *                                                     defined user wise so that can select as required")
 *   shared[tableId]   = { name: { prefs, by, at } }   named views an admin published for everyone
 * A table opens with mine ?? default ?? its built-in look. Loaded once at sign-in (before pages draw),
 * saved a moment after the last change. Filters and search stay in the browser (GhTable, localStorage).
 * A layout kept only in this browser before this (localStorage) is sent once as the user's own view.
 * Picking a named view puts its layout on the table as the user's own view (mine, with view = its name).
 *   colNames[tableId] = { columnKey: shown name }      header names an admin set (user, 2026-11-30: "double click on
 *                                                     header and change name … only admin and superadmin … directory");
 *                                                     every user's tables show them; Settings › Header names lists all
 * Every table reports its columns once per session (reportColumns) so the header directory knows them.
 */
import { useSyncExternalStore } from 'react'
import { uiPrefsAPI } from '@/services/api'

export const ALL_TABLES = '*'
const EMPTY = { loaded: false, loading: false, defaults: {}, mine: {}, views: {}, shared: {}, colNames: {}, admin: false, user: null }
let state = { ...EMPTY }
const subs = new Set()
const notify = () => { state = { ...state }; subs.forEach(f => f()) }
const subscribe = (cb) => { subs.add(cb); return () => subs.delete(cb) }
export const tablePrefs = () => state
/** The store; a component calling it redraws when views load or change. */
export function useTablePrefs() { return useSyncExternalStore(subscribe, tablePrefs, tablePrefs) }

let inflight = null
/** Load once per sign-in; pages wait for it (ProtectedRoute) so every table opens with its saved view. */
export function ensureTablePrefs() {
  if (state.loaded || inflight) return inflight || Promise.resolve(state)
  state = { ...state, loading: true }
  inflight = uiPrefsAPI.load()
    .then(r => {
      const d = r.data?.data || {}
      state = { ...state, loaded: true, loading: false, defaults: d.defaults || {}, mine: d.mine || {},
                views: d.views || {}, shared: d.shared_views || {}, colNames: d.col_names || {}, admin: !!d.admin, user: d.user || null }
      migrateLocal()
      notify()
      return state
    })
    .catch(() => { state = { ...state, loaded: true, loading: false }; notify(); return state })   // tables still work, built-in look
    .finally(() => { inflight = null })
  return inflight
}
export function resetTablePrefs() { state = { ...EMPTY }; inflight = null; notify() }

/** A table's saved layout: { prefs, source: 'mine' | 'default' | null } */
export function layoutFor(tid) {
  if (state.mine[tid]) return { prefs: state.mine[tid], source: 'mine' }
  if (state.defaults[tid]) return { prefs: state.defaults[tid].prefs, source: 'default' }
  return { prefs: null, source: null }
}
/** Display for all tables: the default's keys, the user's own over them */
export function allTablesDisplay() {
  return { ...(state.defaults[ALL_TABLES]?.prefs || {}), ...(state.mine[ALL_TABLES] || {}) }
}

const timers = {}
/** The user's own view of a table — saved on the server a moment after the last change. */
export function saveMine(tid, prefs, meta = {}) {
  state = { ...state, mine: { ...state.mine, [tid]: prefs } }
  notify()
  clearTimeout(timers[tid])
  timers[tid] = setTimeout(() => {
    uiPrefsAPI.saveMine({ table_id: tid, prefs, label: meta.label, page: meta.page || window.location.pathname }).catch(() => {})
  }, 800)
}
/** Back to default: the user's own view goes (server too). */
export async function clearMine(tid) {
  clearTimeout(timers[tid])
  const mine = { ...state.mine }
  delete mine[tid]
  state = { ...state, mine }
  notify()
  try { await uiPrefsAPI.clearMine(tid) } catch { /* the next sign-in reloads */ }
}
/** Admin: this layout becomes everyone's default; the admin's own view of it goes (they now see the default). */
export async function saveDefault(tid, prefs, meta = {}) {
  if (tid === ALL_TABLES && prefs && 'headerNames' in prefs) { const { headerNames, ...rest } = prefs; prefs = rest }   // eslint-disable-line no-unused-vars
  await uiPrefsAPI.saveDefault({ table_id: tid, prefs, label: meta.label, page: meta.page || window.location.pathname })
  const defaults = { ...state.defaults, [tid]: { prefs, label: meta.label, page: meta.page || window.location.pathname, updated_by: state.user, updated_at: new Date().toISOString() } }
  state = { ...state, defaults }
  await clearMine(tid)
}
/** Admin: remove a default (Settings › Table defaults) */
export async function clearDefault(tid) {
  await uiPrefsAPI.clearDefault(tid)
  const defaults = { ...state.defaults }
  delete defaults[tid]
  state = { ...state, defaults }
  notify()
}

// ── named views ───────────────────────────────────────────────────────────────────────────────
/** A table's named views: { mine: [{ name, prefs, by, at }], shared: [...] }, each sorted by name */
export function viewsOf(tid) {
  const list = (o) => Object.entries(o || {}).map(([name, v]) => ({ name, ...v }))
    .sort((a, b) => a.name.localeCompare(b.name, undefined, { numeric: true, sensitivity: 'base' }))
  return { mine: list(state.views[tid]), shared: list(state.shared[tid]) }
}
/** Keep a layout under a name (shared: published for everyone — admins). The same name replaces it. */
export async function saveView(tid, name, prefs, { shared = false, label, page } = {}) {
  const r = await uiPrefsAPI.saveView({ table_id: tid, name, prefs, shared, label, page: page || window.location.pathname })
  const views = r.data?.data?.views || {}
  const key = shared ? 'shared' : 'views'
  state = { ...state, [key]: { ...state[key], [tid]: views } }
  notify()
}
/** Delete a named view (shared: one published for everyone — admins). */
export async function deleteView(tid, name, { shared = false } = {}) {
  await uiPrefsAPI.deleteView(tid, name, shared)
  const key = shared ? 'shared' : 'views'
  const t = { ...(state[key][tid] || {}) }
  delete t[name]
  const all = { ...state[key] }
  if (Object.keys(t).length) all[tid] = t; else delete all[tid]
  state = { ...state, [key]: all }
  notify()
}

// ── header names ──────────────────────────────────────────────────────────────────────────────
/** Admin: shown header names — items [{ table_id, col_key, name ('' = back to the default), default_label, table_label, page }] */
export async function setColNames(items) {
  const r = await uiPrefsAPI.setColNames(items)
  state = { ...state, colNames: r.data?.data?.col_names || state.colNames }
  notify()
  return r.data?.data?.changed || 0
}
const reported = new Set()
/** A table drew these columns: tell the header directory once per session (per table and set of columns). */
export function reportColumns(tid, columns, meta = {}) {
  if (!tid || !columns?.length || !state.loaded) return
  const sig = `${tid}|${columns.map(c => `${c.key}=${c.label}`).join(';')}`
  if (reported.has(sig)) return
  reported.add(sig)
  uiPrefsAPI.reportColumns({ table_id: tid, columns, table_label: meta.label, page: meta.page || window.location.pathname }).catch(() => reported.delete(sig))
}

// Display for all tables, key by key: patch null = all my choices go (back to the default)
export function setAllTablesDisplay(patch) {
  if (patch === null) { clearMine(ALL_TABLES); return }
  const next = Object.fromEntries(Object.entries({ ...(state.mine[ALL_TABLES] || {}), ...patch }).filter(([, v]) => v != null))
  if (Object.keys(next).length) saveMine(ALL_TABLES, next, { label: 'All tables' })
  else clearMine(ALL_TABLES)
}

// ── once per sign-in: layouts kept only in this browser become the user's own view ──────────────
// (a real choice only — hidden columns, widths, groups or a table's own Display; the column order every
// table writes on its own is not a choice). Each key is sent once (marked in localStorage).
const LAYOUT_KEYS = ['v', 'dv', 'widths', 'hidden', 'order', 'bandOrder', 'sort', 'display', 'bandMap', 'userBands', 'bandNames']
function migrateLocal() {
  let ls
  try { ls = window.localStorage } catch { return }
  if (!ls) return
  const sent = (k) => ls.getItem(`ars.uiprefs.sent.${k}`)
  const mark = (k) => { try { ls.setItem(`ars.uiprefs.sent.${k}`, '1') } catch { /* full */ } }
  for (let i = 0; i < ls.length; i++) {
    const k = ls.key(i)
    if (!k || k.startsWith('ars.') || sent(k) || state.mine[k]) continue
    let p
    try { p = JSON.parse(ls.getItem(k) || 'null') } catch { continue }
    if (!p || typeof p !== 'object' || Array.isArray(p) || !('v' in p) || !('order' in p || 'hidden' in p)) continue
    const real = (p.hidden?.length) || (p.widths && Object.keys(p.widths).length) || (p.bandMap && Object.keys(p.bandMap).length)
      || (p.userBands?.length) || (p.dv === 2 && p.display && Object.keys(p.display).length)
    mark(k)
    if (!real) continue
    saveMine(k, Object.fromEntries(LAYOUT_KEYS.filter(x => p[x] != null).map(x => [x, p[x]])))
  }
  // Display for all tables kept in this browser (2026-11-19 build) → the user's own
  const g = (() => { try { return JSON.parse(ls.getItem('ars.tables.display') || 'null') } catch { return null } })()
  if (g && Object.keys(g).length && !state.mine[ALL_TABLES] && !sent('ars.tables.display')) {
    mark('ars.tables.display')
    saveMine(ALL_TABLES, g, { label: 'All tables' })
  }
}
