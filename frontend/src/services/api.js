import axios from 'axios'
import toast from 'react-hot-toast'
import { rememberReturn } from '@/utils/returnTo'

const API_BASE = import.meta.env.VITE_API_URL || '/api/v1'

// Log actual API configuration
console.log(`🔌 API Configuration:
  Base URL: ${API_BASE}
  Environment: ${import.meta.env.MODE}
  Dev: ${import.meta.env.DEV}
  Prod: ${import.meta.env.PROD}
`);

const api = axios.create({ baseURL: API_BASE, timeout: 300000 }) // 5 minute timeout for complex calculations

// ── FA & CONS global busy tracker ───────────────────────────────────────────
// Counts in-flight /fa-cons/ requests so one shared progress bar can signal
// "working…" on EVERY FA & CONS page + process (load, calculate, upload, run,
// save, export) — no per-button wiring. Subscribe from <FaConsBusyBar/>.
const _faBusy = { count: 0, label: '' }
const _faSubs = new Set()
const _faNotify = () => _faSubs.forEach(fn => { try { fn({ ..._faBusy }) } catch { /* noop */ } })
export const faBusy = {
  subscribe(fn) { _faSubs.add(fn); fn({ ..._faBusy }); return () => _faSubs.delete(fn) },
  get: () => ({ ..._faBusy }),
}
const _faLabel = (config) => {
  const u = String(config?.url || ''), m = String(config?.method || 'get').toLowerCase()
  if (u.includes('/stock/calculate')) return 'Calculating stock & MSA…'
  if (u.includes('/stock/results')) return 'Loading stock…'
  if (u.includes('/mbq/upload')) return 'Uploading MBQ…'
  if (u.includes('/store-list/upload')) return 'Uploading stores…'
  if (u.includes('/alloc/run')) return 'Running allocation…'
  if (u.includes('/gap')) return 'Building gap report…'
  if (u.includes('/sloc-settings/sync')) return 'Syncing SLOCs…'
  if (u.includes('/sloc-settings/stock-totals')) return 'Loading SLOC stock…'
  if (u.includes('/export') || config?.responseType === 'blob') return 'Exporting…'
  if (['post', 'put', 'delete'].includes(m)) return 'Saving…'
  return 'Loading…'
}
// Only real work blocks the screen (2026-11-30 speed review: every page open, hover and background refresh froze the
// FA & CONS pages behind the overlay): writes (POST / PUT / PATCH / DELETE — save, calculate, run, upload), exports
// (blob downloads) and GETs that ask for it with { faBusy: true }. Plain loads show the page's own loading state.
const _faBlocks = (config) => {
  const m = String(config?.method || 'get').toLowerCase()
  return m !== 'get' || config?.responseType === 'blob' || config?.faBusy === true
}
const _faStart = (config) => {
  if (String(config?.url || '').startsWith('/fa-cons/') && _faBlocks(config)) {
    config._faBusy = true
    _faBusy.count += 1
    _faBusy.label = _faLabel(config)
    _faNotify()
  }
}
const _faEnd = (config) => {
  if (config?._faBusy) {
    _faBusy.count = Math.max(0, _faBusy.count - 1)
    if (_faBusy.count === 0) _faBusy.label = ''
    _faNotify()
  }
}

// ── User actions waiting for the server (idle sign-out job guard) ──────────
// Requests that change something or download (POST / PUT / PATCH / DELETE,
// blob GETs) — not background polls ({ quiet: true }) or /auth/ calls. While
// one is waiting the idle clock does not run (components/layout/IdleSignOut).
let _actions = 0
export const actionsInFlight = () => _actions
const _actStart = (config) => {
  const m = String(config?.method || 'get').toLowerCase()
  if (config?.quiet || String(config?.url || '').startsWith('/auth/')) return
  if (m !== 'get' || config?.responseType === 'blob') { config._act = true; _actions += 1 }
}
const _actEnd = (config) => {
  if (config?._act) { config._act = false; _actions = Math.max(0, _actions - 1) }
}

// Close the server session of a token (sign-out). Bypasses the interceptors:
// the token is about to be dropped, so a 401 here must not redirect.
export const serverLogout = (token) => (token
  ? axios.post(`${API_BASE}/auth/logout`, null, { headers: { Authorization: `Bearer ${token}` }, timeout: 5000 }).catch(() => {})
  : Promise.resolve())

// Request interceptor: attach JWT
api.interceptors.request.use((config) => {
  const token = localStorage.getItem('access_token')
  if (token) config.headers.Authorization = `Bearer ${token}`
  _faStart(config)
  _actStart(config)
  return config
})

// Response interceptor: handle 401, errors
api.interceptors.response.use(
  (res) => { _faEnd(res.config); _actEnd(res.config); return res },
  async (error) => {
    _faEnd(error.config)
    _actEnd(error.config)
    const status = error.response?.status
    if (status === 401) {
      // Try refresh
      const refresh = localStorage.getItem('refresh_token')
      if (refresh && !error.config._retry) {
        error.config._retry = true
        try {
          const { data } = await axios.post(`${API_BASE}/auth/refresh`, { refresh_token: refresh })
          localStorage.setItem('access_token', data.access_token)
          localStorage.setItem('refresh_token', data.refresh_token)
          error.config.headers.Authorization = `Bearer ${data.access_token}`
          return api(error.config)
        } catch (e) {
          if (e?.response?.status === 503) {              // ARS is busy: not a reason to sign the user out
            if (error.config.quiet !== true) toast.error(e.response.data?.detail || 'ARS is busy, please try again in a minute.')
            return Promise.reject(e)
          }
          localStorage.clear()
          rememberReturn(window.location.pathname + window.location.search)
          window.location.href = '/login'
        }
      } else {
        localStorage.clear()
        rememberReturn(window.location.pathname + window.location.search)
        window.location.href = '/login'
      }
    }
    // Per-request opt-out: callers that poll in the background (active-job,
    // summary, config) pass { quiet: true } so transient timeouts/network
    // blips don't spam toasts. They retry on their own cadence.
    const quiet = error.config?.quiet === true || (status === 503 && error.config?.quietBusy === true)
    // FastAPI 422s may carry `detail` as a list of {loc, msg}; flatten it so
    // every caller's toast shows readable text instead of nothing.
    const data = error.response?.data
    if (data && Array.isArray(data.detail)) {
      data.detail = data.detail
        .map(d => {
          const field = (d?.loc || []).filter(p => !['body', 'query', 'path'].includes(p)).pop()
          return field ? `${String(field).replace(/_/g, ' ')}: ${d?.msg}` : d?.msg
        })
        .filter(Boolean)
        .join('; ') || 'Invalid request'
    }
    // No answer in time (axios "timeout of 60000ms exceeded"): plain words, and the
    // fact that matters — the server may still be doing it (2026-12-10).
    if (!error.response && (error.code === 'ECONNABORTED' || /^timeout of \d+ms exceeded$/.test(error.message || ''))) {
      const secs = Math.round((error.config?.timeout || 0) / 1000)
      error.message = `No answer from the server${secs ? ` in ${secs >= 120 ? `${Math.round(secs / 60)} min` : `${secs} s`}` : ''} — `
        + 'it may still be working on it. Wait a little and check (Refresh) before trying again.'
    }
    const msg = data?.detail || error.message
    if (status !== 401 && !quiet) toast.error(msg)
    return Promise.reject(error)
  }
)

// ============== Background calls (Cloudflare 100 s) ==============
// arsv3 sits behind Cloudflare, which ends any request whose answer has not
// started within 100 s (error 524) while the server keeps working — the page
// showed an error and pressing again started a second copy (for an approve or
// delete: the work twice). A call made through `bg.*` adds ?background=true:
// the server answers at once with a call id and runs the same request behind
// (backend app/middleware/background_calls.py); this polls GET /calls/{id}
// every 1–2 s, then reads GET /calls/{id}/result — the endpoint's own answer
// (JSON, a file, or an error with its status) — so the caller gets exactly what
// a direct call returned. The same request sent again while it runs joins it.
// Spec: public/docs/manual/start.md › Long requests (background calls).
const BG_MAX_WAIT_MS = 60 * 60 * 1000

const _bgSleep = (ms, signal) => new Promise((resolve, reject) => {
  if (signal?.aborted) { reject(new DOMException('Stopped waiting', 'AbortError')); return }
  const t = setTimeout(resolve, ms)
  signal?.addEventListener('abort', () => { clearTimeout(t); reject(new DOMException('Stopped waiting', 'AbortError')) }, { once: true })
})

const _bgFail = (message, status, config) => {
  const e = new Error(message)
  e.config = config
  e.response = { status, data: { detail: message } }
  if (!config?.quiet) toast.error(message)
  return e
}

// the {call} of a 202 start answer (also when the caller asked for a blob), else null
const _bgCallOf = async (res) => {
  if (res?.status !== 202 || !res.headers?.['x-background-call']) return null
  let body = res.data
  if (typeof Blob !== 'undefined' && body instanceof Blob) body = JSON.parse(await body.text())
  else if (body instanceof ArrayBuffer) body = JSON.parse(new TextDecoder().decode(body))
  return body?.data?.call || null
}

// The same call made again in this tab while one is in flight shares it (pages
// that re-read on a timer — GRT ALC Overview every 3 s, Listing summary during
// a run — wait on one call instead of stacking up). The server joins too.
const _bgInflight = new Map()
const _bgKey = (config) => {
  const d = config.data
  if (config.signal || (typeof FormData !== 'undefined' && d instanceof FormData) ||
      (typeof Blob !== 'undefined' && d instanceof Blob)) return null
  try {
    return JSON.stringify([String(config.method || 'get').toLowerCase(), config.url, config.params || null,
      d === undefined ? null : d, config.responseType || null])
  } catch { return null }
}

/**
 * Run one axios request config as a background call; resolves / rejects like
 * api.request(config) would. onTick(call) gets every poll ({what, state, seconds}).
 * config.signal stops the waiting, not the server work.
 */
export function viaBackground(config, opts = {}) {
  const key = _bgKey(config)
  if (key && _bgInflight.has(key)) return _bgInflight.get(key)
  const p = _viaBackground(config, opts)
  if (key) {
    _bgInflight.set(key, p)
    const drop = () => { if (_bgInflight.get(key) === p) _bgInflight.delete(key) }
    p.then(drop, drop)
  }
  return p
}

async function _viaBackground(config, { onTick } = {}) {
  const busy = { url: config.url, method: config.method, responseType: config.responseType }
  _faStart(busy)                       // FA & CONS busy bar stays on while the work runs
  try {
    // The start answers as soon as the server has the request (202, under a second).
    // It still gets the caller's own time limit (at least 60 s), with or without a body
    // (2026-12-10, user: "what about timeout of 60000ms exceeded. suggest solution for
    // resolve permanent"): a server that answers directly — no user in the token, an
    // older server, a route with its own flag — runs the whole work inside the start,
    // and a 60 s cut there showed "timeout of 60000ms exceeded" while the server went
    // on working (pressing again started a second copy). Was: 60 s for a call
    // without a body (Compare, downloads, approve / revert / delete …).
    const startTimeout = Math.max(60000, config.timeout || 300000)
    const res = await api.request({ ...config, params: { ...(config.params || {}), background: true }, timeout: startTimeout })
    let c = await _bgCallOf(res)
    if (!c) return res                 // a server without background calls answered directly
    onTick?.(c)
    const t0 = Date.now()
    let misses = 0
    while (c.state === 'running') {
      if (Date.now() - t0 > BG_MAX_WAIT_MS) {
        throw _bgFail(`${c.what} is still running on the server after 60 minutes. Sending it again joins it.`, 504, config)
      }
      await _bgSleep(c.seconds < 10 ? 1000 : 2000, config.signal)
      try {
        const { data: p } = await api.get(`/calls/${c.id}`, { quiet: true, timeout: 30000, signal: config.signal })
        c = p.data
        misses = 0
        onTick?.(c)
      } catch (e) {
        if (config.signal?.aborted) throw e
        const lost = e?.response?.status === 404
        // 503 = ARS is busy: it answers, so the work goes on; waits about 7 minutes of nothing but busy
        misses += e?.response?.status === 503 ? 0.2 : 1
        if (lost || misses >= 5) {
          throw _bgFail(lost ? (e.response.data?.detail || 'The server no longer has this request.')
            : 'Lost touch with the server while this was running. Check whether it took effect before trying again.',
          lost ? 410 : 503, config)
        }
      }
    }
    // done or failed: the endpoint's own answer, through the usual interceptors (errors toast as before)
    // ARS busy while reading it (503 that is not the work's own answer): read again, never "try again" for work that is done
    const own = c.state === 'failed' ? c.status : c.result?.status
    for (let i = 1; ; i++) {
      try {
        return await api.get(`/calls/${c.id}/result`, {
          responseType: config.responseType, timeout: 300000, quiet: config.quiet, signal: config.signal, quietBusy: own !== 503,
        })
      } catch (e) {
        if (e?.response?.status !== 503 || own === 503 || config.signal?.aborted) throw e
        if (i >= 10) {
          throw _bgFail(`${c.what} has ended, but ARS is too busy to show its answer. Refresh the page and check before doing it again.`, 503, config)
        }
        await _bgSleep(3000, config.signal)
      }
    }
  } finally {
    _faEnd(busy)
  }
}

// Same shape as api.get / post / put / delete, run as background calls.
export const bg = {
  get: (url, cfg = {}) => viaBackground({ ...cfg, method: 'get', url }),
  delete: (url, cfg = {}) => viaBackground({ ...cfg, method: 'delete', url }),
  post: (url, data, cfg = {}) => viaBackground({ ...cfg, method: 'post', url, data }),
  put: (url, data, cfg = {}) => viaBackground({ ...cfg, method: 'put', url, data }),
}

// ============== Auth ==============
export const authAPI = {
  login: (username, password) => api.post('/auth/login', { username, password }),
  me: () => api.get('/auth/me'),
  updateProfile: (data) => api.put('/auth/profile', data),
  changePassword: (data) => api.post('/auth/change-password', data),
  // Jobs this user started that still run (idle sign-out waits for them)
  runningJobs: () => api.get('/auth/running-jobs', { quiet: true, timeout: 20000 }),
}

export const systemAPI = {
  buildInfo: () => api.get('/system/build-info'),
}

// ============== Users ==============
export const usersAPI = {
  list: (params) => api.get('/users', { params }),
  get: (id) => api.get(`/users/${id}`),
  create: (data) => api.post('/users', data),
  update: (id, data) => api.put(`/users/${id}`, data),
  // extra fields (Department, Designation …) + their saved values
  fields: () => api.get('/users/fields'),
  createField: (data) => api.post('/users/fields', data),
  updateField: (id, data) => api.put(`/users/fields/${id}`, data),
  deleteField: (id) => api.delete(`/users/fields/${id}`),
  orderFields: (ids) => api.post('/users/fields/order', { ids }),
  renameValue: (id, old_value, new_value) => api.post(`/users/fields/${id}/rename-value`, { old_value, new_value }),
  unlock: (id) => api.post(`/users/${id}/unlock`),
  delete: (id) => api.delete(`/users/${id}`),
}

// ============== Roles ==============
export const rolesAPI = {
  list: (params) => api.get('/roles', { params }),
  accessCatalog: () => api.get('/roles/access-catalog'),
  create: (data) => api.post('/roles', data),
  update: (id, data) => api.put(`/roles/${id}`, data),
  delete: (id) => api.delete(`/roles/${id}`),
  permissions: () => api.get('/roles/permissions'),
  assignPermissions: (id, data) => api.post(`/roles/${id}/permissions`, data),
}

// ============== RLS ==============
export const rlsAPI = {
  stores: () => api.get('/rls/stores'),
  storeAccess: (uid) => api.get(`/rls/store-access/${uid}`),
  addStoreAccess: (data) => api.post('/rls/store-access', data),
  deleteStoreAccess: (uid, code) => api.delete(`/rls/store-access/${uid}/${code}`),
  regionAccess: (uid) => api.get(`/rls/region-access/${uid}`),
  addRegionAccess: (data) => api.post('/rls/region-access', data),
  columnRestrictions: (table) => api.get(`/rls/column-restrictions/${table}`),
  myColumnRestrictions: (table) => api.get(`/rls/my-column-restrictions/${table}`),
  addColumnRestrictions: (data) => api.post('/rls/column-restrictions', data),
  bulkColumnRestrictions: (data) => api.post('/rls/column-restrictions/bulk', data),
  deleteColumnRestriction: (id) => api.delete(`/rls/column-restrictions/${id}`),
  tableAccess:          (table) => api.get(`/rls/table-access/${table}`),
  bulkTableAccess:      (data) => api.post('/rls/table-access/bulk', data),
  tableAccessByRole:    (roleId) => api.get(`/rls/table-access-by-role/${roleId}`),
  // data scope — store / product hierarchy rules (app/services/rls_scope.py)
  hierarchy:        (dim) => api.get(`/rls/hierarchy/${dim}`),
  scopeSummary:     () => api.get('/rls/scope-rules/summary'),
  scopeRules:       (params) => api.get('/rls/scope-rules', { params }),
  addScopeRules:    (data) => api.post('/rls/scope-rules', data),
  deleteScopeRule:  (id) => api.delete(`/rls/scope-rules/${id}`),
  deleteLegacyGrant: (kind, id) => api.delete(`/rls/scope-legacy/${kind}/${id}`),
  userScope:        (uid) => api.get(`/rls/scope/${uid}`),
  myScope:          () => api.get('/rls/my-scope'),
  scopedPages:      () => api.get('/rls/scoped-pages'),
}

// ============== Tables ==============
export const tablesAPI = {
  list: (params) => api.get('/tables', { params }),
  listAll: (params) => api.get('/tables/database/all', { params }),
  listAllVisible: () => api.get('/tables/database/all', { params: { visible_only: true } }),
  schema: (name) => api.get(`/tables/${name}/schema`),
  create: (data) => api.post('/tables', data),
  alter: (name, data) => api.put(`/tables/${name}/alter`, data),
  reorderColumns: (name, columns) => api.put(`/tables/${name}/reorder-columns`, { columns }),
  delete: (name) => api.delete(`/tables/${name}`),
  data: (name, params) => api.get(`/tables/${name}/data`, { params }),
  // Truncate now runs as a background job — returns { job_id } immediately.
  // Use truncateProgress(jobId) to poll a progress bar (TRUNCATE TABLE is
  // milliseconds; batched DELETE fallback reports per-batch progress).
  truncate: (name) => api.delete(`/tables/${name}/data`),
  truncateProgress: (jobId) => api.get(`/tables/truncate/progress/${jobId}`),
  rowCount: (name) => api.get(`/tables/${name}/row-count`),
  settings: (name) => api.get(`/tables/${name}/settings`),
  updateSettings: (name, params) => api.put(`/tables/settings/${name}`, null, { params }),
  allSettings: () => api.get('/tables/settings/all'),
  distinct: (name, column, params) => api.get(`/tables/${name}/distinct/${column}`, { params }),
  exportSettings: () => api.get('/tables/export/settings'),
  updateExportSettings: (settings) => api.post('/tables/export/settings', settings),
  // Table permissions
  tablePermissions: () => api.get('/tables/permissions'),
  allowedTables: (action) => api.get('/tables/permissions/allowed', { params: { action } }),
  saveTablePermissions: (permissions) => api.post('/tables/permissions', permissions),
  // Export jobs
  startExportJob: (data) => api.post('/tables/export/jobs/start', data),
  listExportJobs: (limit = 20) => api.get('/tables/export/jobs', { params: { limit } }),
  getExportJobStatus: (jobId) => api.get(`/tables/export/jobs/${jobId}`),
  deleteExportJob: (jobId) => api.delete(`/tables/export/jobs/${jobId}`),
  downloadExportJob: (jobId) => `/api/v1/tables/export/jobs/${jobId}/download`,
}

// ============== Data Operations ==============
export const dataAPI = {
  upsert: (data) => api.post('/data/upsert', data),
  update: (data) => api.put('/data/update', data),
  delete: (data) => api.post('/data/delete', data),
}

// ============== Upload ==============
export const uploadAPI = {
  upload: (formData, onProgress) =>
    bg.post('/upload/', formData, {
      headers: { 'Content-Type': 'multipart/form-data' },
      onUploadProgress: onProgress,
      timeout: 300000,
    }),
  uploadAsync: (formData, onProgress) =>
    api.post('/upload/async', formData, {
      headers: { 'Content-Type': 'multipart/form-data' },
      onUploadProgress: onProgress,
      timeout: 60000,  // Shorter timeout since it's async
    }),
  preview: (formData) =>
    api.post('/upload/preview', formData, {
      headers: { 'Content-Type': 'multipart/form-data' },
    }),
  sheets: (formData) =>
    api.post('/upload/sheets', formData, {
      headers: { 'Content-Type': 'multipart/form-data' },
    }),
  // Job management
  listJobs: (limit = 20) => api.get('/upload/jobs', { params: { limit } }),
  listAllJobs: (limit = 50) => api.get('/upload/jobs/all', { params: { limit } }),
  getJob: (jobId) => api.get(`/upload/jobs/${jobId}`),
  cancelJob: (jobId, force = false) => api.post(`/upload/jobs/${jobId}/cancel`, null, { params: { force } }),
  deleteJob: (jobId) => api.delete(`/upload/jobs/${jobId}`),
  queueStatus: () => api.get('/upload/queue/status'),
}

// ============== MSA Analysis ==============
export const msaAPI = {
  // Configuration & Discovery
  getColumns: (archDate) => api.get('/msa/columns', { params: archDate ? { arch_date: archDate } : {} }),
  // archDate = a back-dated run's archive copy (yyyy-mm-dd, Super Admin only); empty = live
  getDistinct: (column, date, filters, archDate) => api.get('/msa/distinct', {
    params: {
      column,
      ...(date && { date }),
      ...(filters && { filters }),
      ...(archDate && { arch_date: archDate })
    }
  }),
  // Back-dated run (Super Admin): the ET_MSA_STK__ARCH copies to pick from
  archCopies: (refresh = false) => api.get('/msa/arch-copies', { params: refresh ? { refresh: true } : {}, timeout: 60000 }),
  loadConfig: (configName) => api.get(`/msa/load/${configName}`),
  saveConfig: (payload) => api.post('/msa/config', payload),
  
  // Filtering & Data Loading
  applyFilters: (payload) => api.post('/msa/filter', payload),
  
  // Debug endpoints
  debugTestDate: (date) => api.get(`/msa/debug/test-date`, { params: { date } }),
  
  // Calculation
  calculate: (payload) => bg.post('/msa/calculate', payload),
  
  // Pivot Tables
  generatePivot: (payload) => api.post('/msa/pivot', payload),
  
  // Save Results
  save: (payload) => api.post('/msa/save', payload),
  
  // Stored Results Management (with Sequence Tracking)
  getStoredSequences: (limit = 10) => api.get('/msa/results/sequences', { params: { limit } }),
  getStoredResults: (sequenceId, table = 'msa') => api.get(`/msa/results/${sequenceId}`, { params: { table } }),
  getSequenceSummary: (sequenceId) => api.get(`/msa/results/${sequenceId}/summary`),

  // Warehouse SLOC pool management (ARS_MSA_SLOC_SETTINGS — Fresh/GRT)
  slocSettings: () => api.get('/msa/sloc-settings'),
  updateSlocSetting: (sloc, payload) => api.put(`/msa/sloc-settings/${encodeURIComponent(sloc)}`, payload),
  bulkSlocSettings: (list) => api.put('/msa/sloc-settings', list),
  syncSlocSettings: () => api.post('/msa/sloc-settings/sync'),

  // Legacy
  run: (payload) => api.post('/msa/run', payload),
}

// ============== Audit ==============
export const auditAPI = {
  list: (params) => api.get('/audit', { params }),
  get: (id) => api.get(`/audit/${id}`),
}

// ============== Settings ==============
export const settingsAPI = {
  getAll: () => api.get('/settings'),
  get: (category) => api.get(`/settings/${category}`),
  update: (category, settings) => api.put('/settings', { category, settings }),
  testConnection: (config) => api.post('/settings/test-connection', config || {}),
  // Database tab uses this instead of update(): tests, saves to JSON + .env,
  // and hot-reloads the live engines so the app reconnects to the new server
  // without a process restart.
  applyDatabase: (config) => api.post('/settings/database/apply', config || {}),
  testEmail: (to) => api.post('/settings/test-email', { to_address: to }),
  systemInfo: () => api.get('/settings/system/info'),
  // Backup
  listBackups: () => api.get('/settings/backup/list'),
  createBackup: (database) => api.post('/settings/backup/create', { database }),
  deleteBackup: (filename) => api.delete(`/settings/backup/${filename}`),
}

// ============== WhatsApp (Meta Cloud API) Configuration ==============
// Dedicated, DB-backed config (encrypted token) — separate from the generic
// app_settings.json path. Powers the Settings → WhatsApp tab.
export const whatsappConfigAPI = {
  getConfig:      ()       => api.get('/settings/whatsapp/config'),
  saveConfig:     (cfg)    => api.put('/settings/whatsapp/config', cfg || {}),
  testConnection: (cfg)    => api.post('/settings/whatsapp/test-connection', cfg || {}, { timeout: 30000 }),
  verifyTemplate: (cfg)    => api.post('/settings/whatsapp/verify-template', cfg || {}, { timeout: 30000 }),
  sendTest:       (body)   => api.post('/settings/whatsapp/send-test', body || {}, { timeout: 30000 }),
  status:         (live=false) => api.get('/settings/whatsapp/status', { params: { live } }),
  audit:          (limit=50)   => api.get('/settings/whatsapp/audit', { params: { limit } }),
}



// ============== Store Stock (Data Preparation) ==============
// DB columns: kpi (NVARCHAR) and status ('Active' | 'Inactive')
export const storeStockAPI = {
  getSlocSettings: ()           => api.get('/store-stock/sloc-settings'),
  syncSlocs:       ()           => api.post('/store-stock/sync'),
  updateSloc:      (sloc, data) => api.put(`/store-stock/sloc-settings/${encodeURIComponent(sloc)}`, data),
  bulkUpdate:      (items)      => api.put('/store-stock/sloc-settings', { items }),
  // SLOC category list (ARS_SLOC_CATEGORY)
  listCategories:  ()           => api.get('/store-stock/sloc-categories'),
  addCategory:     (data)       => api.post('/store-stock/sloc-categories', data),
  editCategory:    (code, data) => api.put(`/store-stock/sloc-categories/${encodeURIComponent(code)}`, data),
  removeCategory:  (code)       => api.delete(`/store-stock/sloc-categories/${encodeURIComponent(code)}`),
}

// ============== FA & CONS (Project-store & consumables data foundation) ======
export const faConsAPI = {
  // SLOC selection (per stream FA/CONS, per scope STORE/MSA)
  listSloc:   (stream, scope) => api.get('/fa-cons/sloc-settings', { params: { stream, ...(scope ? { scope } : {}) } }),
  bulkSloc:   (items)         => api.put('/fa-cons/sloc-settings', { items }),
  syncSloc:   (stream, force = false) => api.post('/fa-cons/sloc-settings/sync', null, { params: { stream, ...(force ? { force: true } : {}) } }),
  slocStockTotals: (stream, { date, force } = {}) => api.get('/fa-cons/sloc-settings/stock-totals', { params: { stream, ...(date ? { date } : {}), ...(force ? { force: true } : {}) }, timeout: 120000 }),
  // Dedicated FA/CONS MSA + store-stock calc
  stockCalc:  (stream, date, divs) => bg.post('/fa-cons/stock/calculate', null, { params: { stream, ...(date ? { date } : {}), ...(divs && divs.length ? { divs: divs.join(',') } : {}) }, timeout: 600000 }),
  stockResults: (stream, scope, sequence_id, grain) => api.get('/fa-cons/stock/results', { params: { stream, scope, ...(sequence_id ? { sequence_id } : {}), ...(grain ? { grain } : {}), limit: 200000 }, timeout: 120000 }),
  stockSequences: (stream)    => api.get('/fa-cons/stock/sequences', { params: stream ? { stream } : {} }),
  stockFreshness: (refresh)   => api.get('/fa-cons/stock/freshness', { params: refresh ? { refresh: true } : {}, timeout: 60000 }),
  stockDates:     ()          => api.get('/fa-cons/stock/dates', { timeout: 60000 }),
  // MBQ master — single upload; system auto-segregates FA/CONS by DIV. stream optional (view filter).
  listMbq:    (stream)        => api.get('/fa-cons/mbq', { params: stream ? { stream } : {} }),
  saveMbq:    (data)          => api.post('/fa-cons/mbq', data),
  removeMbq:  (id, reason)     => api.delete(`/fa-cons/mbq/${id}`, { params: reason ? { reason } : {} }),
  mbqHistory: (st_cd, ref_art) => api.get('/fa-cons/mbq/history', { params: { ...(st_cd ? { st_cd } : {}), ...(ref_art ? { ref_art } : {}) } }),
  mbqChangeReview: (params) => api.get('/fa-cons/mbq/change-review', { params }),
  mbqChangeReviewExport: (params) => api.get('/fa-cons/mbq/change-review/export', { params, responseType: 'blob', timeout: 300000 }),
  mbqSessions: (params) => api.get('/fa-cons/mbq/sessions', { params }),
  mbqRequests: ()            => api.get('/fa-cons/mbq/requests'),
  mbqDecide:  (id, decision, note) => bg.post(`/fa-cons/mbq/requests/${id}/decide`, { decision, note }, { timeout: 600000 }),
  mbqRequestDownload: (id)  => api.get(`/fa-cons/mbq/requests/${id}/download`, { responseType: 'blob', timeout: 120000 }),
  uploadMbq:  (formData, { dryRun = false, reason, onProgress } = {}) => bg.post('/fa-cons/mbq/upload', formData,
                { params: { dry_run: dryRun, ...(reason ? { reason } : {}) }, headers: { 'Content-Type': 'multipart/form-data' }, onUploadProgress: onProgress, timeout: 300000 }),
  templateMbq: ()            => api.get('/fa-cons/mbq/template', { responseType: 'blob' }),
  exportMbq:  (stream)        => api.get('/fa-cons/mbq/export', { params: stream ? { stream } : {}, responseType: 'blob', timeout: 300000 }),
  setSourceType: (ref_art, value, stream) => api.post('/fa-cons/mbq/source-type', { ref_art, value, ...(stream ? { stream } : {}) }),
  // UPC Store List
  storeList:        ()          => api.get('/fa-cons/store-list'),
  storeValidation:  ()          => api.get('/fa-cons/store-list/validation'),
  storeAdd:         (body)      => api.post('/fa-cons/store-list', body),
  storeAddMissing:  (source, status) => api.post('/fa-cons/store-list/add-missing', null, { params: { source, ...(status ? { status } : {}) } }),
  storeRemove:      (id)        => api.delete(`/fa-cons/store-list/${id}`),
  storeUpload:      (fd, { onProgress } = {}) => bg.post('/fa-cons/store-list/upload', fd,
                       { headers: { 'Content-Type': 'multipart/form-data' }, onUploadProgress: onProgress, timeout: 300000 }),
  storeHistory:     (st_cd)     => api.get('/fa-cons/store-list/history', { params: st_cd ? { st_cd } : {} }),
  storeTemplate:    ()          => api.get('/fa-cons/store-list/template', { responseType: 'blob' }),
  storeSave:        (rows)      => api.post('/fa-cons/store-list/save', { rows }),
  storeSources:     ()          => api.get('/fa-cons/store-list/sources'),
  // Allocation (Phase B)
  // body: { stream, store_scope, stores?, maj_cats?, rdcs?, allow_old_stock? } — 409 STOCK_CHECK = ask, then run with allow_old_stock
  allocRun:      (body) => bg.post('/fa-cons/alloc/run', body, { timeout: 300000, quiet: true }),
  allocOptions:  (stream, store_scope) => api.get('/fa-cons/alloc/options', { params: { stream, store_scope }, timeout: 120000 }),
  allocSubmit:   (id)          => api.post(`/fa-cons/alloc/sessions/${id}/submit`),
  allocDecide:   (id, decision, note) => bg.post(`/fa-cons/alloc/sessions/${id}/decide`, { decision, note }, { timeout: 300000 }),
  allocCancel:   (id, reason)  => api.post(`/fa-cons/alloc/sessions/${id}/cancel`, { reason }),
  allocRdcSummary: (session_id) => api.get('/fa-cons/alloc/rdc-summary', { params: { session_id } }),
  settings:      ()            => api.get('/fa-cons/settings'),
  saveSettings:  (values)      => api.put('/fa-cons/settings', values),
  allocSessions: ()            => api.get('/fa-cons/alloc/sessions'),
  allocLeftOut:  (id)          => api.get(`/fa-cons/alloc/sessions/${id}/left-out`),
  allocResults:  (session_id)  => api.get('/fa-cons/alloc/results', { params: { session_id } }),
  allocArticles: (session_id, ref_id) => api.get('/fa-cons/alloc/articles', { params: { session_id, ref_id } }),
  allocSaveArticles: (session_id, ref_id, items) => api.post('/fa-cons/alloc/articles', { session_id, ref_id, items }),
  // FA & CONS Pending Alloc + Gap Report pages removed 2026-11-30 — pending is managed in Pending Allocation
}

// GRT ALC — Bin-to-Bin Transfer (/b2b). Check and load are background jobs:
// each returns an upload_id at once; poll upload(id) for progress.
export const b2bAPI = {
  overview:       ()        => bg.get('/b2b/overview', { timeout: 120000 }),
  repairTables:   ()        => api.post('/b2b/repair-tables'),
  settings:       ()        => api.get('/b2b/settings'),
  saveSettings:   (values)  => api.put('/b2b/settings', { values }),
  resetSettings:  (keys)    => api.post('/b2b/settings/reset', { keys: keys || null }),
  uploadDefaults: ()        => api.get('/b2b/upload/defaults'),
  folder:         (folder)  => api.get('/b2b/upload/folder', { params: folder ? { folder } : {} }),
  checkPath:      (body)    => api.post('/b2b/upload/check-path', body),
  checkFile:      (file, { mode, sheets, bin_rdc, swap_store_cols }) => {
    const fd = new FormData()
    fd.append('file', file)
    fd.append('mode', mode || 'OVERWRITE')
    fd.append('sheets', (sheets || ['bin', 'store', 'req']).join(','))
    fd.append('bin_rdc', bin_rdc || '')
    fd.append('swap_store_cols', swap_store_cols ? 'true' : 'false')
    return api.post('/b2b/upload/check-file', fd, {
      headers: { 'Content-Type': 'multipart/form-data' }, timeout: 10 * 60 * 1000,
    })
  },
  load:           (id)      => api.post(`/b2b/upload/${id}/load`),
  cancel:         (id)      => api.post(`/b2b/upload/${id}/cancel`),
  upload:         (id)      => api.get(`/b2b/upload/${id}`),
  uploads:        (limit)   => api.get('/b2b/uploads', { params: { limit: limit || 15 } }),
  // Step 3 · Build MBQ
  mbq:            ()        => api.get('/b2b/mbq'),
  buildMbq:       ()        => api.post('/b2b/mbq/build'),
  mbqBuild:       (id)      => api.get(`/b2b/mbq/build/${id}`),
  cancelBuild:    (id)      => api.post(`/b2b/mbq/build/${id}/cancel`),
  mbqRows:        (params)  => api.get('/b2b/mbq/rows', { params, timeout: 60000 }),
  mbqExplain:     (store, art) => api.get('/b2b/mbq/explain', { params: { store, art } }),
  // Step 4 · Run Allocation
  runPage:        ()        => api.get('/b2b/run', { timeout: 60000 }),
  startRun:       (body)    => api.post('/b2b/run', body),
  runSession:     (id)      => api.get(`/b2b/run/${id}`),
  cancelRun:      (id)      => api.post(`/b2b/run/${id}/cancel`),
  sessions:       (limit)   => api.get('/b2b/sessions', { params: { limit: limit || 30 } }),
  deleteSession:  (id)      => api.delete(`/b2b/sessions/${id}`, { params: { confirm: 'DELETE' } }),
  // Step 5 · Sessions & Pick List
  session:        (id)      => api.get(`/b2b/sessions/${id}`),
  sessionLines:   (id, params) => api.get(`/b2b/sessions/${id}/lines`, { params }),
  sessionPicks:   (id, params) => api.get(`/b2b/sessions/${id}/picks`, { params }),
  sessionLeft:    (id, params) => api.get(`/b2b/sessions/${id}/leftovers`, { params }),
  sessionWhy:     (id, store, art) => api.get(`/b2b/sessions/${id}/why`, { params: { store, art: art || undefined }, timeout: 120000 }),
  compareSessions: (a, b)   => api.get('/b2b/sessions/compare', { params: { a, b } }),
  exportSession:  (id, kind) => bg.get(`/b2b/sessions/${id}/export`, { params: { kind }, responseType: 'blob', timeout: 600000 }),
  // Reports
  gap:            (sid)     => api.get('/b2b/gap', { params: sid ? { session_id: sid } : {}, timeout: 300000 }),
  gapSheetCsv:    (sid, key) => api.get(`/b2b/gap/sheet/${key}`, { params: sid ? { session_id: sid } : {}, responseType: 'blob', timeout: 300000 }),
  gapWorkbook:    (sid)     => bg.get('/b2b/gap/workbook', { params: sid ? { session_id: sid } : {}, responseType: 'blob', timeout: 600000 }),
  extractObjects: ()        => api.get('/b2b/extract/objects'),
  extractParse:   (fd)      => api.post('/b2b/extract/parse', fd, { headers: { 'Content-Type': 'multipart/form-data' } }),
  extractPreview: (body)    => api.post('/b2b/extract/preview', body, { timeout: 300000 }),
  extractDownload: (body)   => bg.post('/b2b/extract/download', body, { responseType: 'blob', timeout: 600000 }),
}

// 1SZ ALC — size allocation (/sz1). Builds and runs are background jobs: each
// returns an id at once; poll build(id) / runSession(id) for progress.
export const sz1API = {
  status:         ()        => api.get('/sz1/status', { timeout: 120000 }),
  readiness:      (scope)   => api.get('/sz1/readiness', { params: { scope }, timeout: 120000 }),
  // Review: the rows behind one readiness item (item.has_rows) — read only
  // bg.*: runs as a background call (Cloudflare ends requests at 100 s); resolves like api.*
  readinessRows:  (scope, key, top) => bg.get(`/sz1/readiness/${scope}/items/${encodeURIComponent(key)}/rows`, { params: top ? { top } : {}, timeout: 300000 }),
  // reads every row before the first byte, like readinessRows: a background call too
  exportReadiness: (scope, key) => bg.get(`/sz1/readiness/${scope}/items/${encodeURIComponent(key)}/export`, { responseType: 'blob', timeout: 600000 }),
  repairTables:  ()        => api.post('/sz1/repair-tables'),
  repairBalances: ()        => bg.post('/sz1/repair-balances', null, { timeout: 300000 }),
  preview:        (step, values) => bg.post(`/sz1/preview/${step}`, values ? { values } : null, { timeout: 600000 }),
  settings:       ()        => api.get('/sz1/settings'),
  saveSettings:   (values)  => api.put('/sz1/settings', { values }),
  resetSettings:  ()        => api.post('/sz1/settings/reset'),
  startBuild:     (step)    => api.post(`/sz1/build/${step}`, null, { params: { confirm: true } }),
  build:          (id)      => api.get(`/sz1/build/${id}`),
  builds:         (step)    => api.get('/sz1/builds', { params: { step } }),
  clearBuilds:    (step)    => api.delete('/sz1/builds', { params: { step, confirm: 'CLEAR' } }),
  gap:            ()        => api.get('/sz1/gap', { timeout: 120000 }),
  gapRows:        (params)  => api.get('/sz1/gap/rows', { params, timeout: 120000 }),
  exportGap:      (params)  => api.get('/sz1/gap/export', { params, responseType: 'blob', timeout: 600000 }),
  // Master data quality (read only; the server keeps the findings 5 min). key = A … F
  quality:        (refresh) => bg.get('/sz1/quality', { params: refresh ? { refresh: true } : {}, timeout: 300000 }),
  qualityRows:    (key, params) => bg.get(`/sz1/quality/${key}/rows`, { params, timeout: 300000 }),
  qualityDistinct: (key, params) => api.get(`/sz1/quality/${key}/distinct`, { params, timeout: 120000 }),
  exportQuality:  (key, params) => api.get(`/sz1/quality/${key}/export`, { params, responseType: 'blob', timeout: 600000 }),
  rows:           (step, params) => api.get(`/sz1/rows/${step}`, { params, timeout: 120000 }),
  distinct:       (kind, params) => api.get(`/sz1/distinct/${kind}`, { params, timeout: 120000 }),
  exportBuilt:    (step, params) => api.get(`/sz1/export/${step}`, { params, responseType: 'blob', timeout: 900000 }),
  runPage:        ()        => api.get('/sz1/run', { timeout: 120000 }),
  // ?background=true: answers at once with {call}; poll call(id) — see components/sz1/sz1Background.js (Cloudflare ends requests at 100 s)
  validateStores: (text, stock_basis) => api.post('/sz1/stores/validate', { text, stock_basis }, { params: { background: true }, timeout: 60000 }),
  parseStores:    (fd)      => api.post('/sz1/stores/parse', fd, { headers: { 'Content-Type': 'multipart/form-data' } }),
  runPreview:     (body)    => api.post('/sz1/run/preview', body, { params: { background: true }, timeout: 60000 }),
  // What-if: the run body + variants [{key, cross_rdc, protect_other, one_source}]. Writes nothing.
  simulate:       (body, signal) => api.post('/sz1/run/simulate', body, { params: { background: true }, timeout: 60000, signal }),
  // body: codes, mode, weight_mj, sequence, stock_basis, cross_rdc, protect_other, one_source, note
  startRun:       (body)    => api.post('/sz1/run', { protect_other: true, one_source: true, ...body }, { params: { background: true }, timeout: 60000 }),
  // a background call: {state: running|done|failed, seconds, result | error}
  call:           (id, signal) => api.get(`/calls/${id}`, { signal, timeout: 30000, quietBusy: true }),   // shared route (old /sz1/calls/{id} still answers)
  runSession:     (id)      => api.get(`/sz1/run/${id}`),
  cancelRun:      (id)      => api.post(`/sz1/run/${id}/cancel`),
  sessions:       (limit)   => api.get('/sz1/sessions', { params: { limit: limit || 50 } }),
  sessionLines:   (id, params) => api.get(`/sz1/sessions/${id}/lines`, { params, timeout: 120000 }),
  exportSession:  (id, only) => api.get(`/sz1/sessions/${id}/export`, { params: { only }, responseType: 'blob', timeout: 900000 }),
  deleteSession:  (id)      => bg.delete(`/sz1/sessions/${id}`, { params: { confirm: 'DELETE' }, timeout: 300000 }),
  // Parked → Approved (ARS_PEND_ALC) lifecycle. recheck is read-only; approve/revert need ACT_1SZ_APPROVE.
  recheck:        (id)      => bg.get(`/sz1/sessions/${id}/recheck`, { timeout: 120000 }),
  approve:        (id)      => bg.post(`/sz1/sessions/${id}/approve`, null, { timeout: 300000 }),
  revert:         (id)      => bg.post(`/sz1/sessions/${id}/revert`, null, { timeout: 300000 }),
  discard:        (id)      => bg.post(`/sz1/sessions/${id}/discard`),
  // Re-runs the same stores and options on the stock that is left; returns {session_id} — poll it like a run.
  refit:          (id)      => bg.post(`/sz1/sessions/${id}/refit`, null, { timeout: 300000 }),
  removeStores:   (id, stores) => bg.post(`/sz1/sessions/${id}/remove-stores`, { stores }),
  sessionPend:    (id)      => api.get(`/sz1/sessions/${id}/pend`),
}

// BIN2BIN ALC — whole-bin allocation (/bin2bin). Inventory / requirement builds
// and runs are background jobs: each returns an id at once; poll build(id) / run(id).
export const bin2binAPI = {
  overview:       ()         => api.get('/bin2bin/overview', { timeout: 120000 }),
  repairTables:   ()         => api.post('/bin2bin/repair-tables'),
  settings:       ()         => api.get('/bin2bin/settings'),
  saveSettings:   (values)   => api.put('/bin2bin/settings', { values }),
  resetSettings:  ()         => api.post('/bin2bin/settings/reset'),
  builds:         (kind, limit) => api.get('/bin2bin/builds', { params: { kind, limit } }),
  build:          (id)       => api.get(`/bin2bin/build/${id}`),
  cancelBuild:    (id)       => api.post(`/bin2bin/build/${id}/cancel`),
  // A · store list (preview writes nothing; build is quick and synchronous)
  scopeOptions:   ()         => api.get('/bin2bin/scope/options', { timeout: 120000 }),
  scopePreview:   (params)   => api.post('/bin2bin/scope/preview', { params }, { timeout: 120000 }),
  scopeBuild:     (params)   => api.post('/bin2bin/scope/build', { params }, { timeout: 120000 }),
  scopeStores:    (id, included) => api.get(`/bin2bin/scope/${id}/stores`, { params: { included } }),
  // B · bin inventory
  invSource:      ()         => api.get('/bin2bin/inventory/source', { timeout: 120000 }),
  invPreview:     (params)   => bg.post('/bin2bin/inventory/preview', { params }, { timeout: 600000 }),
  invBuild:       (params)   => api.post('/bin2bin/inventory/build', { params }, { timeout: 120000 }),
  invBins:        (id, params) => api.get(`/bin2bin/inventory/${id}/bins`, { params, timeout: 120000 }),
  invBin:         (id, bin)  => api.get(`/bin2bin/inventory/${id}/bins/${encodeURIComponent(bin)}`),
  // C · requirement
  reqPreview:     (params)   => bg.post('/bin2bin/req/preview', { params }, { timeout: 600000 }),
  reqBuild:       (params)   => api.post('/bin2bin/req/build', { params }, { timeout: 120000 }),
  reqRows:        (id, params) => api.get(`/bin2bin/req/${id}/rows`, { params, timeout: 120000 }),
  // D · validate & freeze
  packCandidate:  ()         => bg.get('/bin2bin/pack/candidate', { timeout: 600000 }),
  freeze:         ()         => bg.post('/bin2bin/pack', null, { timeout: 600000 }),
  packCurrent:    ()         => api.get('/bin2bin/pack/current'),
  // run — warehouse_rule is required on every run (no default)
  gates:          (pack_id, rule) => api.get('/bin2bin/run/gates', { params: { pack_id, rule }, timeout: 120000 }),
  simulate:       (body)     => bg.post('/bin2bin/run/simulate', body, { timeout: 900000 }),
  startRun:       (body)     => api.post('/bin2bin/run', body, { timeout: 120000 }),
  run:            (id)       => api.get(`/bin2bin/run/${id}`),
  runControl:     (id, action) => api.post(`/bin2bin/run/${id}/${action}`),
  // sessions
  sessions:       (limit)    => api.get('/bin2bin/sessions', { params: { limit: limit || 50 } }),
  session:        (id)       => api.get(`/bin2bin/sessions/${id}`),
  aligned:        (id, params) => api.get(`/bin2bin/sessions/${id}/aligned`, { params, timeout: 120000 }),
  binRows:        (id, bin)  => api.get(`/bin2bin/sessions/${id}/aligned/${encodeURIComponent(bin)}`),
  unaligned:      (id, params) => api.get(`/bin2bin/sessions/${id}/unaligned`, { params, timeout: 120000 }),
  stores:         (id)       => api.get(`/bin2bin/sessions/${id}/stores`),
  categories:     (id)       => api.get(`/bin2bin/sessions/${id}/categories`),
  log:            (id, params) => api.get(`/bin2bin/sessions/${id}/log`, { params, timeout: 120000 }),
  why:            (id, bin)  => api.get(`/bin2bin/sessions/${id}/why`, { params: { bin }, timeout: 120000 }),
  exportSession:  (id, what) => api.get(`/bin2bin/sessions/${id}/export`, { params: { what }, responseType: 'blob', timeout: 900000 }),
  deleteSession:  (id)       => bg.delete(`/bin2bin/sessions/${id}`, { params: { confirm: 'DELETE' }, timeout: 300000 }),
  // 4 · Approve & release (bba_approve_service)
  approveQueue:   ()         => api.get('/bin2bin/approve/queue', { timeout: 120000 }),
  recheck:        (id, exclude_bins = []) => bg.post(`/bin2bin/sessions/${id}/recheck`, { exclude_bins }, { timeout: 600000 }),
  approve:        (id, exclude_bins = [], note) => bg.post(`/bin2bin/sessions/${id}/approve`, { exclude_bins, note }, { timeout: 900000 }),
  revert:         (id)       => bg.post(`/bin2bin/sessions/${id}/revert`, null, { timeout: 900000 }),
  discard:        (id, note) => api.post(`/bin2bin/sessions/${id}/discard`, { note }),
  transferList:   (id, top)  => api.get(`/bin2bin/sessions/${id}/transfer-list`, { params: { fmt: 'json', top }, timeout: 300000 }),
  transferFile:   (id, fmt)  => bg.get(`/bin2bin/sessions/${id}/transfer-list`, { params: { fmt }, responseType: 'blob', timeout: 900000 }),
  locks:          (params)   => api.get('/bin2bin/locks', { params, timeout: 120000 }),
  releaseLock:    (id, reason) => api.post(`/bin2bin/locks/${id}/release`, { reason }),
  // the bin's articles as a ready Pend ALC › Adhoc Close upload (session BBA-<id> filled)
  lockAdhocFile:  (id)       => api.get(`/bin2bin/locks/${id}/adhoc-close-file`, { responseType: 'blob', timeout: 120000 }),
  autoRelease:    ()         => bg.post('/bin2bin/locks/auto-release', null, { timeout: 600000 }),
}

/** Save a blob response as a file, using the server's file name. */
export function saveBlob(res, fallback) {
  const cd = res.headers?.['content-disposition'] || ''
  const name = (cd.match(/filename="?([^";]+)"?/) || [])[1] || fallback
  // access: export-open — download helper; each caller's button checks can(page, 'EXPORT')
  const url = URL.createObjectURL(res.data)
  const a = document.createElement('a'); a.href = url; a.download = name; a.click()
  setTimeout(() => URL.revokeObjectURL(url), 5000)
  return name
}

// ============== What's New: versions and features; older daily notes ==============
export const releaseNotesAPI = {
  versions:      ()         => api.get('/release-notes/versions'),
  version:       (id)       => api.get(`/release-notes/versions/${id}`),
  waiting:       ()         => api.get('/release-notes/waiting'),
  addFeature:    (id, body) => api.post(`/release-notes/versions/${id}/features`, body),
  updateFeature: (id, body) => api.put(`/release-notes/features/${id}`, body),
  hideFeature:   (id)       => api.delete(`/release-notes/features/${id}`),
  // older notes, one per day (until 24 Jul 2026)
  list:   (params)      => api.get('/release-notes/entries', { params }),
  update: (id, body)    => api.put(`/release-notes/entries/${id}`, body),
  remove: (id)          => api.delete(`/release-notes/entries/${id}`),
}

// ============== Business Rules (Settings > Business Rules) ==============
export const businessRulesAPI = {
  list:    ()            => api.get('/business-rules'),
  update:  (key, body)   => api.put(`/business-rules/${key}`, body),
  history: (key, limit)  => api.get(`/business-rules/${key}/history`, { params: { limit } }),
}

// ============== Server: the second process (Settings > Server) ==============
export const serverAPI = {
  status:        (fresh) => api.get('/server/status', { params: fresh ? { fresh: true } : {} }),
  jobs:          ()   => api.get('/server/jobs'),
  secondProcess: (on) => api.put('/server/second-process', { on }),
  versionMaster: (on) => api.put('/server/version-master', { on }),
  sendAgain:     (id) => api.post(`/server/jobs/${id}/send-again`),
}

// ============== History & Archive (Settings > History & Archive) ==============
export const historyArchiveAPI = {
  overview: ()              => api.get('/history-archive'),
  update:   (table, body)   => api.put(`/history-archive/policies/${encodeURIComponent(table)}`, body),
  add:      (body)          => api.post('/history-archive/policies', body),
  sessions: (params)        => api.get('/history-archive/sessions', { params }),
  runs:     (params)        => api.get('/history-archive/runs', { params }),
  changes:  (params)        => api.get('/history-archive/changes', { params }),
  preview:  (tables)        => api.post('/history-archive/preview', { tables: tables || null }, { timeout: 300000 }),
  run:      (tables)        => api.post('/history-archive/run', { tables: tables || null }),
  runState: ()              => api.get('/history-archive/run-state'),
}

// ============== Grid Builder (Data Preparation > Store Stock) ==============
export const gridBuilderAPI = {
  getColumns:  ()           => api.get('/grid-builder/columns'),
  listGrids:   ()           => api.get('/grid-builder/grids'),
  createGrid:  (data)       => api.post('/grid-builder/grids', data),
  updateGrid:  (id, data)   => api.put(`/grid-builder/grids/${id}`, data),
  deleteGrid:  (id)         => api.delete(`/grid-builder/grids/${id}`),
  // archDate = back-dated run: store stock from ET_STORE_STOCK__ARCH of that day (Super Admin only); empty = live
  runGrid:     (id, archDate) => bg.post(`/grid-builder/grids/${id}/run`, null, { timeout: 600000, ...(archDate ? { params: { arch_date: archDate } } : {}) }),
  runAll:      (archDate)   => api.post('/grid-builder/run-all', null, { timeout: 30000, ...(archDate ? { params: { arch_date: archDate } } : {}) }),
  archCopies:  (refresh = false) => api.get('/grid-builder/arch-copies', { params: refresh ? { refresh: true } : {}, timeout: 60000 }),
  runAllStatus:()           => api.get('/grid-builder/run-all/status', { quiet: true, timeout: 15000 }),
  reorder:     (sequence)   => api.put('/grid-builder/reorder', { sequence }),
  calcPreview: ()           => api.get('/grid-builder/calculation-preview'),
  buildCalcTables: ()       => bg.post('/grid-builder/build-calc-tables', null, { timeout: 600000 }),
  hierarchyGaps: (opts={})  => api.get('/grid-builder/hierarchy/gaps', { quiet: true, timeout: 30000, ...opts }),
  // Sec-cap growth matrix (spec 2026-07-08) — single global toggle + editable cont% bands.
  getGrowthMatrix:  ()     => api.get('/grid-builder/growth-matrix'),
  saveGrowthMatrix: (data) => api.put('/grid-builder/growth-matrix', data),
}

// ============== Merge Rules (ARS_MERGE_RULES — drives MERGE_<col> derivation) ==============
export const mergeRulesAPI = {
  list:         ()             => api.get('/merge-rules'),
  sourceCols:   ()             => api.get('/merge-rules/source-cols'),
  create:       (data)         => api.post('/merge-rules', data),
  update:       (id, data)     => api.put(`/merge-rules/${id}`, data),
  remove:       (id)           => api.delete(`/merge-rules/${id}`),
  refresh:      (sourceCol)    => bg.post(`/merge-rules/refresh/${encodeURIComponent(sourceCol)}`, null, { timeout: 300000 }),
  bulk:         (rules, refresh_after=true) =>
                                   bg.post('/merge-rules/bulk', { rules, refresh_after }, { timeout: 600000 }),
}

// ============== Data Dictionary ==============
export const dataDictionaryAPI = {
  list:   (q)        => api.get('/data-dictionary', { params: q ? { q } : {} }),
  create: (data)     => api.post('/data-dictionary', data),
  update: (id, data) => api.put(`/data-dictionary/${id}`, data),
  remove: (id)       => api.delete(`/data-dictionary/${id}`),
  exportXlsx: (q)    => api.get('/data-dictionary/export', { params: q ? { q } : {}, responseType: 'blob' }),
}

// ============== Listing (Data Preparation) ==============
// Polling calls (config, summary, activeJob, allocProgress) pass quiet:true
// + a short timeout so transient backend pressure during a Generate run
// doesn't spam the user with timeout toasts.
const _POLL = { quiet: true, timeout: 30000 }
// Foreground (quiet:false) callers — initial page load, explicit refresh —
// run with no timeout: a cold Azure SQL connection can take well over 30s
// on the first config/summary query and we'd rather wait than fail.
const _FOREGROUND = { timeout: 0 }
const _pollOrForeground = (opts) => (opts?.quiet ? { ..._POLL, ...opts } : { ..._FOREGROUND, ...opts })
export const listingAPI = {
  // config / summary default to foreground (long timeout, error toast). Pass
  // { quiet: true } from background pollers to suppress the toast and use the
  // shorter polling timeout.
  config:       (opts={}) => api.get('/listing/config',  _pollOrForeground(opts)),
  // MIX factor per MAJ_CAT (option slot plan Phase 2) — page default is the run setting mix_factor
  mixFactor:        ()        => api.get('/listing/mix-factor'),
  saveMixFactor:    (row)     => api.put('/listing/mix-factor', row),
  deleteMixFactor:  (majCat)  => api.delete(`/listing/mix-factor/${encodeURIComponent(majCat)}`),
  mixFactorLog:     (params)  => api.get('/listing/mix-factor/log', { params }),
  // Size uplift bands per MAJ_CAT (option slot plan Phase 4) — page bands are the run setting size_uplift_bands
  sizeUplift:       ()        => api.get('/listing/size-uplift'),
  saveSizeUplift:   (row)     => api.put('/listing/size-uplift', row),
  deleteSizeUplift: (majCat)  => api.delete(`/listing/size-uplift/${encodeURIComponent(majCat)}`),
  sizeUpliftLog:    (params)  => api.get('/listing/size-uplift/log', { params }),
  generate:     (data, opts) => api.post('/listing/generate', data, { timeout: 600000, ...opts }),
  preview:      (params) => api.get('/listing/preview', { params }),
  summary:      (opts={}) => bg.get('/listing/summary', _pollOrForeground(opts)),
  // Central RDC Pool (spec v1.5 §B9). All five return
  // { central_pool: false } for an Own/Cross session rather than erroring,
  // so callers can render conditionally without special-casing.
  rdcSplitSummary:   (sid, opts={}) => api.get(`/listing/rdc-split/summary/${sid}`,   _pollOrForeground(opts)),
  rdcSplitPicklist:  (sid, params)  => api.get(`/listing/rdc-split/picklist/${sid}`,  { params }),
  rdcSplitDispatch:  (sid)          => api.get(`/listing/rdc-split/dispatch/${sid}`),
  rdcSplitCrossShip: (sid)          => api.get(`/listing/rdc-split/cross-ship/${sid}`),
  rdcSplitResidual:  (sid, params)  => api.get(`/listing/rdc-split/residual/${sid}`,  { params }),
  export:       (params) => bg.get('/listing/export', { params, responseType: 'blob', timeout: 600000 }),
  createFinal:  (data)   => api.post('/listing/create-final', data || {}),
  storeRanking: (params) => api.get('/listing/store-ranking', { params }),
  allocPreview: (params) => api.get('/listing/alloc-preview', { params }),
  finalPreview: (params) => api.get('/listing/final/preview', { params }),
  saveSettings: (data)   => api.post('/listing/settings', data),
  // Parking-mode (Single / Multiple parked sessions).  Read any user;
  // write requires ADMIN / SUPER_ADMIN.  Surfaced in Settings → Application.
  getParkingMode: () => api.get('/listing/parking-mode'),
  setParkingMode: (allow_multi_parked) =>
    api.put('/listing/parking-mode', { allow_multi_parked: !!allow_multi_parked }),
  // Parallel allocation: live progress, manual retry, recent batches.
  allocProgress: (batchId) => api.get('/listing/alloc-progress', { params: { batch_id: batchId }, ..._POLL }),
  retryFailed:   (data)    => bg.post('/listing/retry-failed', data, { timeout: 600000 }),
  allocBatches:  (limit=20) => api.get('/listing/alloc-batches', { params: { limit } }),
  // Live: detect any backend Python job currently running on the server,
  // so the UI can show its session/stage even if it was started elsewhere
  // or the local batch_id was lost (refresh, reopen, etc).
  activeJob:     ()       => api.get('/listing/active-job', _POLL),
  cancelBatch:   (batchId) => api.post('/listing/cancel-batch', { batch_id: batchId }),
  // RDC stock vs alloc, filtered by selected MAJ_CAT(s) — for the live
  // contribution chart on the listing page. Quiet because it's polled on
  // selection change.
  contribution:  (majCats) => api.get('/listing/contribution', {
    params: { maj_cats: (majCats || []).join(',') }, ..._POLL,
  }),
  // Per-store drill-down from the MAJ_CAT modal. rdc is optional —
  // omit to get all stores for the MAJ_CAT (TOTAL column drill-down).
  storeByMajCat: (majCat, rdc) => api.get('/listing/store-by-majcat', {
    params: rdc ? { maj_cat: majCat, rdc } : { maj_cat: majCat },
  }),
  // OPT-wise drill (per MAJ_CAT × RDC). Returns one row per (WERKS,
  // GEN_ART_NUMBER, CLR) with OPT-grain columns (OPT_MBQ, OPT_REQ,
  // MSA_FNL_Q_REM, ALLOC_REMARKS, OPT_PRIORITY_RANK, etc.). Optional
  // `werks` further narrows to one store.
  optSummary: (majCat, rdc, werks) => api.get('/listing/opt-summary', {
    params: {
      maj_cat: majCat,
      ...(rdc   ? { rdc }   : {}),
      ...(werks ? { werks } : {}),
    },
  }),
  // VAR_ART × SZ drill (per OPT). Returns one row per (VAR_ART, SZ)
  // from ARS_ALLOC_WORKING with per-size MBQ/REQ/SHIP/HOLD + audit trail.
  varSummary: (majCat, werks, genArt, clr, rdc) =>
    api.get('/listing/var-summary', {
      params: {
        maj_cat: majCat, werks, gen_art: genArt, clr: clr || '',
        ...(rdc ? { rdc } : {}),
      },
    }),
  // SLOC-wise inventory breakdown for the STORE_STOCK click — returns
  // the dynamic SLOC column sums for the selected (MAJ_CAT, RDC).
  slocBreakdown: (majCat, rdc, werks) => api.get('/listing/sloc-breakdown', {
    params: {
      maj_cat: majCat,
      ...(rdc   ? { rdc }   : {}),
      ...(werks ? { werks } : {}),
    },
  }),
  // Per-session log capture (Logs page).
  sessions:      (params)    => api.get('/listing/sessions', { params }),
  session:       (sid)       => api.get(`/listing/sessions/${sid}`),
  sessionLog:    (sid, tail) => api.get(`/listing/sessions/${sid}/log`, { params: tail ? { tail } : {} }),
  // All tunables + conditions that produced a run (ARS_RUN_PARAMS_AUDIT).
  runParams:     (sid)       => api.get(`/listing/sessions/${sid}/run-params`),
  // Trend chart: catalog of trendable params + per-param series across runs.
  runParamCatalog: ()        => api.get('/listing/run-params/catalog'),
  runParamTrend:   (names, limit = 30) =>
    api.get('/listing/run-params/trend', { params: { params: (names || []).join(','), limit } }),
  killSession:   (sid)       => api.post(`/listing/sessions/${sid}/kill`),
  deleteSession: (sid)       => api.delete(`/listing/sessions/${sid}`),
  // Park-then-promote alloc history: snapshot of ARS_ALLOC_WORKING per
  // run lands in ARS_ALLOC_PARKED awaiting review; on Approve it moves
  // to ARS_ALLOC_HISTORY (permanent record); on Reject it stays parked
  // with PARK_STATUS='REJECTED' for audit.
  parkedRuns:      (includeRejected=false) =>
                    api.get('/listing/parked-runs',
                            { params: { include_rejected: includeRejected }, ..._POLL }),
  // which: 'alloc' (ARS_ALLOC_PARKED) | 'listing' (ARS_LISTING_WORKING_PARKED)
  parkedRunDetail: (sid, params={}) =>
                    api.get(`/listing/parked-runs/${sid}`, { params }),
  // Approve took 505 s median on prod (Cloudflare ends a request at 100 s): a background call
  approveParked:   (sid) => bg.post(`/listing/parked-runs/${sid}/approve`),
  rejectParked:    (sid, note) =>
                    bg.post(`/listing/parked-runs/${sid}/reject`, { note: note || '' }),
  allocHistory:    (params) => api.get('/listing/alloc-history', { params }),
  listingHistory:  (params) => api.get('/listing/listing-history', { params }),
}

// ============== GAP Report (multi-category algorithm review) ==============
export const gapReportAPI = {
  summary:        (params) => bg.get('/gap-report/summary',          { params }),
  excessStk:      (params) => bg.get('/gap-report/excess-stk',       { params }),
  listedNotAlloc: (params) => api.get('/gap-report/listed-not-alloc', { params }),
  skipReason:     (params) => api.get('/gap-report/skip-reason',      { params }),
  holdAnomaly:    (params) => api.get('/gap-report/hold-anomaly',     { params }),
  mbqDeviation:   (params) => api.get('/gap-report/mbq-deviation',    { params }),
  pendAging:      (params) => api.get('/gap-report/pend-aging',       { params }),
  bdcDoReco:      (params) => api.get('/gap-report/bdc-do-reco',      { params }),
  parkedDrift:    (params) => api.get('/gap-report/parked-drift',     { params }),
  export:         (params) => bg.get('/gap-report/export',           { params, responseType: 'blob', timeout: 300000 }),
}

// Reports › MSA vs Alloc review. Store drills of non-MJ grids and the store
// view of non-MJ grids are computed on first request (one listing scan,
// ~15–30 s), hence the longer timeouts.
export const msaAllocReviewAPI = {
  batches:     (params) => api.get('/msa-alloc-review/batches',      { params }),
  grids:       (params) => api.get('/msa-alloc-review/grids',        { params }),
  buildStatus: (params) => api.get('/msa-alloc-review/build-status', { params }),
  build:       (batch_id) => api.post('/msa-alloc-review/build', { batch_id }),
  prebuild:    () => api.get('/msa-alloc-review/prebuild'),                       // pre-builds: RUNNING / WAITING (a listing runs) / ...
  prebuildStop: (batch_id) => api.post('/msa-alloc-review/prebuild/stop', { batch_id }),
  national:    (params) => api.get('/msa-alloc-review/national',     { params, timeout: 120000 }),
  majcat:      (params) => api.get('/msa-alloc-review/majcat',       { params, timeout: 60000 }),
  stores:      (params) => bg.get('/msa-alloc-review/stores',       { params, timeout: 180000 }),
  storeList:   (params) => api.get('/msa-alloc-review/store-list',   { params }),
  storeView:   (params) => api.get('/msa-alloc-review/store-view',   { params, timeout: 180000 }),
  options:     (params) => api.get('/msa-alloc-review/options',      { params, timeout: 120000 }),
  why:         (params) => bg.get('/msa-alloc-review/why',          { params, timeout: 300000 }),
  whyDetail:   (params) => bg.get('/msa-alloc-review/why-detail',   { params, timeout: 300000 }),
  sizeFit:     (params) => bg.get('/msa-alloc-review/size-fit',     { params, timeout: 300000 }),
  sizeFitDetail: (params) => api.get('/msa-alloc-review/size-fit/detail', { params, timeout: 300000 }),
  valueStores: (params) => api.get('/msa-alloc-review/size-fit/value-stores', { params, timeout: 300000 }),
  storeOptions: (params) => api.get('/msa-alloc-review/size-fit/store-options', { params, timeout: 300000 }),
  sizeFitNational: (params) => bg.get('/msa-alloc-review/size-fit/national', { params, timeout: 300000 }),
  storeMsaOptions: (params) => api.get('/msa-alloc-review/size-fit/store-msa-options', { params, timeout: 300000 }),
  storeOptionSizes: (params) => api.get('/msa-alloc-review/size-fit/store-option-sizes', { params, timeout: 300000 }),   // one option at one store, size by size
  storeGrids: (params) => api.get('/msa-alloc-review/size-fit/store-grids', { params, timeout: 300000 }),
  planStores: (params) => api.get('/msa-alloc-review/plan-stores', { params, timeout: 120000 }),
  rdcSplit: (params) => api.get('/msa-alloc-review/rdc-split', { params, timeout: 300000 }),   // every MAJ_CAT by RDC: MSA, GRT stock, pending
  grtPend: (params) => api.get('/msa-alloc-review/grt-pend', { params, timeout: 120000 }),
  overPlan: (params) => api.get('/msa-alloc-review/size-fit/over-plan', { params, timeout: 300000 }),
  overSizes: (params) => api.get('/msa-alloc-review/over-sizes', { params, timeout: 300000 }),
  // excess stock at stores and the GRT (return to RDC) list — By MAJ_CAT / By grid, display + X days
  excess: (params) => api.get('/msa-alloc-review/excess', { params, timeout: 300000 }),
  excessStores: (params) => api.get('/msa-alloc-review/excess/stores', { params, timeout: 300000 }),
  storeFits: (params) => api.get('/msa-alloc-review/size-fit/store-fits', { params, timeout: 300000 }),   // per store: MSA left that fits its short values
  optRem: (params) => api.get('/msa-alloc-review/opt-rem', { params, timeout: 300000 }),           // options with MSA left, pass / all
  optRemOptions: (params) => api.get('/msa-alloc-review/opt-rem/options', { params, timeout: 300000 }),
  excessSplit: (params) => api.get('/msa-alloc-review/excess/split', { params, timeout: 300000 }),   // one MAJ_CAT (at a store) grid by grid
  excessExport: (params) => bg.get('/msa-alloc-review/excess/export', { params, responseType: 'blob', timeout: 300000 }),
  sloc:        (params) => api.get('/msa-alloc-review/sloc',         { params, timeout: 300000 }),
  export:      (params) => bg.get('/msa-alloc-review/export',       { params, responseType: 'blob', timeout: 300000 }),
}

// Reports › Grid Hierarchy — ARS_GRID_HIERARCHY columns, uses, MAJ_CAT matrix,
// checks. Read-only; one call (~2 s, vw_master_product lookup cached 10 min).
export const gridHierarchyReportAPI = {
  report: () => api.get('/grid-hierarchy-report', { timeout: 120000 }),
  save:    (body)   => api.post('/grid-hierarchy-report/save', body, { timeout: 300000 }),
  history: (params) => api.get('/grid-hierarchy-report/history', { params, timeout: 60000 }),
  periods: (params) => api.get('/grid-hierarchy-report/periods', { params, timeout: 60000 }),
  byGrid:  (params) => api.get('/grid-hierarchy-report/by-grid', { params, timeout: 180000 }),
  byGridValues: (params) => api.get('/grid-hierarchy-report/by-grid/values', { params, timeout: 120000 }),
  // the values window's last run + option depth (the first read of a MAJ_CAT × run builds the review's cache)
  byGridDepth: (params) => bg.get('/grid-hierarchy-report/by-grid/depth', { params, timeout: 240000 }),
  byGridDepthStores: (params) => api.get('/grid-hierarchy-report/by-grid/depth/stores', { params, timeout: 240000 }),
  byGridDepthStoreOptions: (params) => api.get('/grid-hierarchy-report/by-grid/depth/store-options', { params, timeout: 240000 }),
  byGridDepthOptionSizes: (params) => api.get('/grid-hierarchy-report/by-grid/depth/option-sizes', { params, timeout: 240000 }),
  endPeriod: (id, body) => api.post(`/grid-hierarchy-report/periods/${id}`, body),
  uploadTemplate: (params) => api.get('/grid-hierarchy-report/upload-template', { params, responseType: 'blob', timeout: 120000 }),
  upload: (file, remarks) => {
    const fd = new FormData()
    fd.append('file', file)
    fd.append('remarks', remarks || '')
    return api.post('/grid-hierarchy-report/upload', fd, { timeout: 300000 })
  },
  export: () => api.get('/grid-hierarchy-report/export', { responseType: 'blob', timeout: 300000 }),
  // approvals (the approver mechanism): saves become requests, approved per MAJ_CAT by data scope
  route:     (body)   => api.post('/grid-hierarchy-report/route', body, { timeout: 60000 }),
  requests:  (params) => api.get('/grid-hierarchy-report/requests', { params, timeout: 60000 }),
  request:   (id)     => api.get(`/grid-hierarchy-report/requests/${id}`, { timeout: 60000 }),
  withdraw:  (id)     => api.post(`/grid-hierarchy-report/requests/${id}/withdraw`),
  resubmit:  (id, body) => api.post(`/grid-hierarchy-report/requests/${id}/resubmit`, body, { timeout: 300000 }),
  decide:    (id, body) => api.post(`/grid-hierarchy-report/requests/${id}/decide`, body, { timeout: 300000 }),
  inbox:     ()       => api.get('/grid-hierarchy-report/inbox', { timeout: 30000 }),
  levels:    ()       => api.get('/grid-hierarchy-report/levels'),
}

// Reports › Grid Stock Validation — RDC stock per grid value vs CONT% plan and store need (read-only)
export const gridStockValidationAPI = {
  report:   (params) => api.get('/grid-stock-validation', { params, timeout: 180000 }),
  stores:   (params) => api.get('/grid-stock-validation/stores', { params, timeout: 120000 }),
  why:      (params) => api.get('/grid-stock-validation/why', { params, timeout: 300000 }),
  whyOptions: (params) => api.get('/grid-stock-validation/why/options', { params, timeout: 300000 }),
  whySizes: (params) => api.get('/grid-stock-validation/why/sizes', { params, timeout: 120000 }),
  articles: (params) => api.get('/grid-stock-validation/articles', { params, timeout: 120000 }),
  checks:   (params) => api.get('/grid-stock-validation/checks', { params, timeout: 180000 }),
  export:   (params) => api.get('/grid-stock-validation/export', { params, responseType: 'blob', timeout: 300000 }),
}

// Reports › MSA Option Status — every option with MSA stock, company level (read-only)
export const msaOptionStatusAPI = {
  report: (params) => api.get('/msa-option-status', { params, timeout: 300000 }),
  stores: (params) => api.get('/msa-option-status/stores', { params, timeout: 180000 }),
  sizes:  (params) => api.get('/msa-option-status/sizes', { params, timeout: 180000 }),
}

// Reports › Slot Board — the Listing run's slot counter (option slot plan Phase 3), read only
export const slotBoardAPI = {
  sources: () => api.get('/slot-board/sources'),
  totals:  () => api.get('/slot-board/totals'),
  walls:   (params) => api.get('/slot-board/walls', { params, timeout: 180000 }),
  lines:   (params) => api.get('/slot-board/lines', { params }),
  noslot:  (params) => api.get('/slot-board/noslot', { params, timeout: 180000 }),
  check:   () => api.get('/slot-board/check', { timeout: 600000 }),
}

// Article pictures (article master bucket): the option's picture, else every picture of the GEN_ART
export const articleImageAPI = {
  get: (params) => api.get('/article-images', { params, timeout: 60000 }),
}

// Season (SSN) of articles for the SSN column of report tables (components/reports/articleSsn.jsx)
export const articleSsnAPI = {
  lookup: (body) => api.post('/article-ssn', body, { timeout: 120000 }),
}

// Reports › CONT% Plan — Master_CONT_<grid> changes through parked requests, approved as
// Settings › Approvals says (backend services/cont_plan.py on services/approvals).
export const contPlanAPI = {
  grids:      () => api.get('/cont-plan/grids'),
  majcats:    (grid) => api.get('/cont-plan/majcats', { params: { grid }, timeout: 120000 }),
  plans:      (grid, maj_cat) => api.get('/cont-plan/plans', { params: { grid, maj_cat }, timeout: 120000 }),
  requests:   (box) => api.get('/cont-plan/requests', { params: { box } }),
  // the header bell: requests waiting for my approval + updates on my own requests (7 days)
  inbox:      () => api.get('/cont-plan/inbox', { timeout: 60000 }),
  request:    (id) => api.get(`/cont-plan/requests/${id}`),
  // a big request (more than 300 plans) comes as one row per MAJ_CAT: its plans per MAJ_CAT, the out-of-date check
  // on its own (one read of the plan table; in the background — a whole grid can take a while)
  requestPlans: (id, maj_cat) => api.get(`/cont-plan/requests/${id}/plans`, { params: { maj_cat } }),
  requestStale: (id) => bg.get(`/cont-plan/requests/${id}/stale`, { timeout: 300000 }),
  history:    (params) => api.get('/cont-plan/history', { params }),
  // who approves (read-only): the CONT% Plan rows of Settings › Approvals with their sets
  levels:     () => api.get('/cont-plan/levels'),
  addPlans:   (body) => api.post('/cont-plan/requests/plans', body),
  removePlan: (id, st_cd, maj_cat) => api.delete(`/cont-plan/requests/${id}/plans`, { params: { st_cd, maj_cat } }),
  rebase:     (id) => api.post(`/cont-plan/requests/${id}/rebase`),
  // kind PERMANENT (for good) or DATED (valid_from today or later, valid_to or null = stays)
  submit:     (id, remarks, kind = 'PERMANENT', valid_from = null, valid_to = null) =>
                api.post(`/cont-plan/requests/${id}/submit`, { remarks, kind, valid_from, valid_to }),
  withdraw:   (id) => api.post(`/cont-plan/requests/${id}/withdraw`),
  decide:     (id, action, comment) => bg.post(`/cont-plan/requests/${id}/decide`, { action, comment }, { timeout: 300000 }),
  periods:    (params) => api.get('/cont-plan/periods', { params }),
  cancelPeriod: (id) => bg.post(`/cont-plan/periods/${id}/cancel`, null, { timeout: 300000 }),
  // the plans of some MAJ_CATs (comma separated, * = all) as an Excel file; layout wide | long | table
  template:   (grid, maj_cat, layout) => bg.get('/cont-plan/template', { params: { grid, maj_cat, layout }, responseType: 'blob', timeout: 900000, quiet: true }),
  // FormData: file, grid, fix (none | proportional | largest), blank (keep | zero), allow_new, allow_unlisted, commit (true = make the draft)
  upload:     (fd) => bg.post('/cont-plan/upload', fd, { headers: { 'Content-Type': 'multipart/form-data' }, timeout: 900000, quiet: true }),
  // the same FormData with report = true: the check of every plan as Excel
  uploadReport: (fd) => bg.post('/cont-plan/upload', fd, { headers: { 'Content-Type': 'multipart/form-data' }, responseType: 'blob', timeout: 900000, quiet: true }),
  // a Get Data job's table (Snowflake → Rep_Data) as the source: the jobs, and the same check / draft / report
  // FormData: job_id, maj_cat (comma list, blank = all) and the upload's fields
  gdJobs:     () => api.get('/cont-plan/gd-jobs', { timeout: 120000, quiet: true }),
  uploadGd:   (fd) => bg.post('/cont-plan/upload-gd', fd, { headers: { 'Content-Type': 'multipart/form-data' }, timeout: 900000, quiet: true }),
  uploadGdReport: (fd) => bg.post('/cont-plan/upload-gd', fd, { headers: { 'Content-Type': 'multipart/form-data' }, responseType: 'blob', timeout: 900000, quiet: true }),
  // the monthly plans: Snowflake → one Get Data job per grid → here (links, Auto, set up, load, runs) — CONT% Plan › Monthly plans
  sfLinks:    () => api.get('/cont-plan/sf-links', { quiet: true }),
  // body: gd_job_id, on_load (update when each Get Data load ends; on by default), update_mode (SUBMIT | APPLY), fix,
  // allow_new, allow_unlisted — the job's schedule is Get Data's own (Get Data › Sync Jobs)
  sfLinkSave: (grid, body) => api.put(`/cont-plan/sf-links/${encodeURIComponent(grid)}`, body, { timeout: 600000, quiet: true }),
  // the month against the plan table (nothing written): no maj_cat = per MAJ_CAT, maj_cat = that MAJ_CAT in Wide
  sfCompare:  (grid, maj_cat, month) => bg.get(`/cont-plan/sf-links/${encodeURIComponent(grid)}/compare`, { params: { maj_cat: maj_cat || undefined, month: month || undefined }, timeout: 900000, quiet: true }),
  // the month converted to an Upload file — layout 'wide' (a column per value) or 'long' (a row per value); maj_cat: comma list, blank = all in the user's scope
  sfDownload: (grid, maj_cat, layout, month) => bg.get(`/cont-plan/sf-links/${encodeURIComponent(grid)}/download`, { params: { maj_cat: maj_cat || undefined, layout: layout || 'wide', month: month || undefined }, responseType: 'blob', timeout: 900000, quiet: true }),
  sfRuns:     (grid, limit = 200) => api.get('/cont-plan/sf-runs', { params: { grid: grid || undefined, limit }, quiet: true }),
  sfRunNow:   (grid, month) => api.post(`/cont-plan/sf-links/${encodeURIComponent(grid)}/run`, null, { params: { month: month || undefined }, quiet: true }),
  sfLoadNow:  (grid) => api.post(`/cont-plan/sf-links/${encodeURIComponent(grid)}/load`, null, { quiet: true }),
  sfSetup:    (body) => api.post('/cont-plan/sf-setup', body, { timeout: 600000, quiet: true }),
  sfSources:  () => api.get('/cont-plan/sf-sources', { timeout: 120000, quiet: true }),
  sfGridAdd:  (body) => api.post('/cont-plan/sf-links', body, { timeout: 600000, quiet: true }),
  sfGridRemove: (grid) => api.delete(`/cont-plan/sf-links/${encodeURIComponent(grid)}`, { params: { job_off: true }, quiet: true }),
  sfMonths:   (grid) => api.get('/cont-plan/sf-months', { params: { grid }, timeout: 120000, quiet: true }),
  // FormData: grid, month (YYYY-MM), maj_cat (comma list, blank = all), fix, allow_new, allow_unlisted, commit — a month read whole plan by plan
  uploadSf:   (fd) => bg.post('/cont-plan/upload-sf', fd, { headers: { 'Content-Type': 'multipart/form-data' }, timeout: 900000, quiet: true }),
  uploadSfReport: (fd) => bg.post('/cont-plan/upload-sf', fd, { headers: { 'Content-Type': 'multipart/form-data' }, responseType: 'blob', timeout: 900000, quiet: true }),
}

// Settings › Approvals — approval sets (A, B, C …), each module's rows (when → set + engine),
// a test of who approves, every module's requests, the edit history (backend services/approvals).
export const approvalsAPI = {
  modules:   () => api.get('/approvals/modules'),
  employees: () => api.get('/approvals/employees'),
  sets:      () => api.get('/approvals/sets'),
  saveSet:   (body) => api.post('/approvals/sets', body),
  deleteSet: (id) => api.delete(`/approvals/sets/${id}`),
  flows:     (module) => api.get('/approvals/flows', { params: module ? { module } : {} }),
  saveFlows: (module, rows, note) => api.put(`/approvals/flows/${module}`, { rows, note }),
  // body: module, maker_mobile, SCOPE and the facts its conditions read (HAS_CO, STORES, MOVE, CONTINUE, MAJ_CATS, VAR_ARTS, STOCK)
  test:      (body) => api.post('/approvals/test', body),
  requests:  (params) => api.get('/approvals/requests', { params }),
  reroute:   (module, ref) => api.post(`/approvals/requests/${module}/${ref}/reroute`, null, { timeout: 120000 }),
  changes:   () => api.get('/approvals/changes'),
  // the header bell: every module's requests waiting for me + what happened to mine (7 days)
  // quiet: a read every minute never shows a toast; fresh = past the 20 s the server keeps the list
  inbox:     (fresh = false) => api.get('/approvals/inbox', { timeout: 60000, quiet: true, params: fresh ? { fresh: true } : {} }),
  // a module on the shared request store (Size A Articles …): /approvals/r/{module}/…
  // submit / decide / resend write the module's save (Manual Entry: up to 150k rows) — background calls, so a
  // long one survives Cloudflare's 100 s limit (?background=true; the same call is joined, never sent twice)
  rSubmit:   (module, body) => bg.post(`/approvals/r/${module}/submit`, body, { timeout: 900000 }),
  rRoute:    (module, body) => api.post(`/approvals/r/${module}/route`, body, { timeout: 120000 }),
  rRequests: (module, params) => api.get(`/approvals/r/${module}/requests`, { params, timeout: 60000 }),
  rRequest:  (module, id) => api.get(`/approvals/r/${module}/requests/${id}`, { timeout: 60000 }),
  rDecide:   (module, id, body) => bg.post(`/approvals/r/${module}/requests/${id}/decide`, body, { timeout: 900000 }),
  rWithdraw: (module, id) => api.post(`/approvals/r/${module}/requests/${id}/withdraw`, null, { timeout: 60000 }),
  rResubmit: (module, id, body) => bg.post(`/approvals/r/${module}/requests/${id}/resubmit`, body, { timeout: 900000 }),
  rLevels:   (module) => api.get(`/approvals/r/${module}/levels`),
  rWaiting:  (module) => api.get(`/approvals/r/${module}/waiting`, { timeout: 60000 }),
}

// Reports › Size Swap — MSA sizes with stock and no size plan; edit
// Master_ALC_INPUT_SWAP_SZ (with history). ~2 s; the plan is cached 5 min.
export const swapSzReportAPI = {
  report:  (params) => api.get('/swap-sz-report', { params, timeout: 120000 }),
  save:    (body)   => api.post('/swap-sz-report/save', body, { timeout: 300000 }),
  history: (params) => api.get('/swap-sz-report/history', { params, timeout: 60000 }),
  export:  ()       => api.get('/swap-sz-report/export', { responseType: 'blob', timeout: 300000 }),
}

// Table views on the server: each user's own view of a table, the admin defaults (store/tablePrefs.js)
export const uiPrefsAPI = {
  load:         ()     => api.get('/ui-prefs', { quiet: true, timeout: 30000 }),
  saveMine:     (body) => api.put('/ui-prefs/mine', body, { quiet: true, timeout: 30000 }),
  clearMine:    (tid)  => api.delete('/ui-prefs/mine', { params: { table_id: tid }, quiet: true, timeout: 30000 }),
  saveDefault:  (body) => api.put('/ui-prefs/default', body, { timeout: 30000 }),
  clearDefault: (tid)  => api.delete('/ui-prefs/default', { params: { table_id: tid }, timeout: 30000 }),
  defaults:     ()     => api.get('/ui-prefs/defaults', { timeout: 30000 }),
  // named views of a table: the user's own, or (admin, shared) published for everyone
  saveView:     (body) => api.put('/ui-prefs/view', body, { timeout: 30000 }),
  deleteView:   (tid, name, shared) => api.delete('/ui-prefs/view', { params: { table_id: tid, name, shared: !!shared }, timeout: 30000 }),
  // header names: a table's columns for the directory (every browser), shown names (admins), the directory (admins)
  reportColumns: (body) => api.post('/ui-prefs/columns', body, { quiet: true, timeout: 30000 }),
  setColNames:  (items) => api.put('/ui-prefs/col-names', { items }, { timeout: 60000 }),
  columns:      ()      => api.get('/ui-prefs/columns', { timeout: 60000 }),
}

// Reports › ALC Report — the MR-ST-MJ ALC GAP REPORT workbook live from the latest run.
// Built once per run in the background (a few minutes); status says how far; a sheet
// comes gzip-compressed, 02-ST-MJ one division at a time.
export const alcReportAPI = {
  status:  ()             => api.get('/alc-report/status', { timeout: 120000 }),
  tab:     (tab, params)  => api.get(`/alc-report/tab/${tab}`, { params, timeout: 180000 }),
  rebuild: ()             => api.post('/alc-report/rebuild', null, { timeout: 60000 }),
  // Excel = the summary sheets (up to 10,000 rows each); CSV = one sheet, every row (big sheets only so)
  exportXlsx: ()          => api.get('/alc-report/export/xlsx', { responseType: 'blob', timeout: 300000 }),
  exportCsv:  (tab)       => api.get('/alc-report/export/csv', { params: { tab }, responseType: 'blob', timeout: 300000 }),
}

// ============== Master › Size A Articles ==============
export const szAVarArtAPI = {
  list:    ()       => api.get('/sz-a-var-art', { timeout: 120000 }),
  check:   (body)   => api.post('/sz-a-var-art/check', body, { timeout: 120000 }),
  save:    (body)   => api.post('/sz-a-var-art/save', body, { timeout: 300000 }),
  history: (params) => api.get('/sz-a-var-art/history', { params, timeout: 60000 }),
  export:  ()       => api.get('/sz-a-var-art/export', { responseType: 'blob', timeout: 300000 }),
}

// ============== Lookup Art Master (Data Preparation) ==============
export const lookupArtMasterAPI = {
  getColumns: () => api.get('/lookup-art-master/columns'),
  preview: (formData) =>
    api.post('/lookup-art-master/preview', formData, {
      headers: { 'Content-Type': 'multipart/form-data' },
      timeout: 300000,
    }),
  run: (formData) =>
    api.post('/lookup-art-master/run', formData, {
      headers: { 'Content-Type': 'multipart/form-data' },
      timeout: 300000,
    }),
  download: (formData) =>
    api.post('/lookup-art-master/download', formData, {
      headers: { 'Content-Type': 'multipart/form-data' },
      responseType: 'blob',
      timeout: 300000,
    }),
}

// ============== Data Checklist ==============
export const checklistAPI = {
  getItems:         ()           => api.get('/checklist/items'),
  getAvailableTables: ()         => api.get('/checklist/available-tables'),
  addItem:          (data)       => api.post('/checklist/items', data),
  updateItem:       (id, data)   => api.put(`/checklist/items/${id}`, data),
  reorder:          (items)      => api.put('/checklist/reorder', { items }),
  stamp:            (tableName)  => api.post(`/checklist/stamp/${encodeURIComponent(tableName)}`),
  deleteItem:       (id)         => api.delete(`/checklist/items/${id}`),
}

// ============== Dev Sync Manager (PROD → DEV table refresh) ==============
export const devSyncAPI = {
  getSettings:     ()              => api.get('/dev-sync/settings'),
  saveSettings:    (data)          => api.put('/dev-sync/settings', data),
  testConnection:  (data)          => api.post('/dev-sync/test-connection', data),
  setupLinkServer: ()              => api.post('/dev-sync/setup-linkserver'),
  discover:        ()              => api.get('/dev-sync/discover'),
  getTables:       ()              => api.get('/dev-sync/tables'),
  addTables:       (items)         => api.post('/dev-sync/tables', { items }),
  updateTable:     (id, data)      => api.put(`/dev-sync/tables/${id}`, data),
  deleteTable:     (id)            => api.delete(`/dev-sync/tables/${id}`),
  bulkToggle:      (ids, active)   => api.post('/dev-sync/tables/bulk-toggle', { table_ids: ids, active }),
  bulkDelete:      (ids)           => api.post('/dev-sync/tables/bulk-delete', { table_ids: ids }),
  clearAll:        ()              => api.post('/dev-sync/tables/clear'),
  run:             (mode, ids, force) => api.post('/dev-sync/run', { mode, table_ids: ids || null, force: !!force }),
}

// ============== UPC Store Tracking ==============
export const upcTrackAPI = {
  list:      (segments)     => api.get('/upc-store-track', { params: segments?.length ? { segments: segments.join(',') } : {} }),
  get:       (stCd)         => api.get(`/upc-store-track/${encodeURIComponent(stCd)}`),
  charts:    (segments)     => api.get('/upc-store-track/charts', { params: segments?.length ? { segments: segments.join(',') } : {} }),
  compare:   ()             => api.get('/upc-store-track/compare'),
  save:      (data)         => api.post('/upc-store-track', data),
  update:    (stCd, data)   => api.put(`/upc-store-track/${encodeURIComponent(stCd)}`, data),
  remove:    (stCd)         => api.delete(`/upc-store-track/${encodeURIComponent(stCd)}`),
  upload:    (formData, onProgress) => api.post('/upc-store-track/upload', formData,
                { headers: { 'Content-Type': 'multipart/form-data' }, onUploadProgress: onProgress, timeout: 300000 }),
  export:    (segments)     => api.get('/upc-store-track/export', { params: segments?.length ? { segments: segments.join(',') } : {}, responseType: 'blob', timeout: 300000 }),
  template:  ()             => api.get('/upc-store-track/template', { responseType: 'blob' }),
  reset:     ()             => api.post('/upc-store-track/reset'),
  history:   (stCd)         => api.get(`/upc-store-track/${encodeURIComponent(stCd)}/history`, { quiet: true }),
  mj:        (stCd, segments) => api.get(`/upc-store-track/${encodeURIComponent(stCd)}/mj`,
                { params: segments?.length ? { segments: segments.join(',') } : {}, quiet: true }),
  // excess control: what to stop — pending allocation → DO/STO → PRD at RDC
  // Short / Excess report: params { segments, stores } (stores = comma list; absent = every Active / Hold)
  gapReportXlsx:   (params) => api.get('/upc-store-track/gap-report/xlsx', { params, responseType: 'blob', timeout: 300000 }),
  excessPlan:      (params) => api.get('/upc-store-track/excess-plan', { params, timeout: 300000 }),
  excessPlanXlsx:  (params) => api.get('/upc-store-track/excess-plan/xlsx', { params, responseType: 'blob', timeout: 300000 }),
  excessAdhocFile: (params) => api.get('/upc-store-track/excess-plan/adhoc-close', { params, responseType: 'blob', timeout: 300000 }),
  // one action as a file: params.step = sto | prd | ptl | held (+ the plan's params)
  excessStepFile:  (params) => api.get('/upc-store-track/excess-plan/step-file', { params, responseType: 'blob', timeout: 300000 }),
  // per-user table layout (hidden columns + widths)
  prefs:     ()             => api.get('/upc-store-track/prefs', { quiet: true }),
  savePrefs: (prefs)        => api.put('/upc-store-track/prefs', prefs, { quiet: true }),
  // bulk layout / display / remarks
  bulkTemplate: ()          => api.get('/upc-store-track/bulk-template', { responseType: 'blob', timeout: 120000 }),
  bulkUpload:   (formData)  => api.post('/upc-store-track/bulk-upload', formData,
                { headers: { 'Content-Type': 'multipart/form-data' }, timeout: 300000 }),
}

// ============== SAP Integration (read-only pulls via MCP gateway) ==============
export const sapAPI = {
  // Connection
  getConnection:  ()        => api.get('/sap/connection'),
  saveConnection: (cfg)     => api.put('/sap/connection', cfg || {}),
  testConnection: ()        => api.post('/sap/connection/test', {}, { timeout: 60000 }),
  // Pull definitions
  listPulls:  ()            => api.get('/sap/pulls'),
  getPull:    (id)          => api.get(`/sap/pulls/${id}`),
  createPull: (data)        => api.post('/sap/pulls', data),
  updatePull: (id, data)    => api.put(`/sap/pulls/${id}`, data),
  enablePull: (id, enabled) => api.post(`/sap/pulls/${id}/enable`, {}, { params: { enabled } }),
  deletePull: (id)          => api.delete(`/sap/pulls/${id}`),
  runPull:    (id)          => api.post(`/sap/pulls/${id}/run`, {}, { timeout: 300000 }),
  // Runs / status
  listRuns:   (params)      => api.get('/sap/runs', { params }),
  schedStatus:()            => api.get('/sap/scheduler/status', { quiet: true }),
  // Explorer (ad-hoc read — never lands data)
  preview:    (body)        => api.post('/sap/preview', body || {}, { timeout: 120000 }),
  odataServices: (env)      => api.get('/sap/odata-services', { params: env ? { env } : {} }),
  // Snowflake door
  snowflakeTest:   ()       => api.post('/sap/snowflake/test', {}, { timeout: 60000 }),
  snowflakeTables: (params) => api.get('/sap/snowflake/tables', { params, timeout: 60000 }),
}

// ============== Snowflake connection (single app-wide config) ==============
// Used by the SAP Snowflake door AND the Report Generation scheduler.
export const snowflakeConfigAPI = {
  getConfig:  ()        => api.get('/settings/snowflake/config'),
  saveConfig: (cfg)     => api.put('/settings/snowflake/config', cfg || {}),
  test:       ()        => api.post('/settings/snowflake/test', {}, { timeout: 60000 }),
  tables:     (params)  => api.get('/settings/snowflake/tables', { params, timeout: 60000 }),
}

// ============== Get Data (Snowflake views → local GD_SF_* tables) ==============
// Every call is quiet: the pages show errors inline or toast them themselves.
const _GD = { quiet: true }
const _GD_SF = { quiet: true, timeout: 330000 }   // Snowflake calls: 5 min statement cap
// Every Get Data endpoint answers { success, message, data }. Anything else —
// e.g. `null` from a backend started before the module existed — becomes one
// clear error instead of a TypeError deep inside a page.
const _gdChecked = (fns) => Object.fromEntries(Object.entries(fns).map(([k, fn]) => [k, (...a) =>
  fn(...a).then((res) => {
    const b = res?.data
    if (!b || typeof b !== 'object' || !('success' in b)) {
      throw new Error('This server has no Get Data API yet — restart the ARS backend so it loads the new module.')
    }
    return res
  })]))
export const getDataAPI = _gdChecked({
  overview:   ()              => api.get('/get-data/overview', _GD),
  sfStatus:   ()              => api.get('/get-data/snowflake/status', _GD),
  sfSchemas:  ()              => api.get('/get-data/snowflake/schemas', _GD_SF),
  sfObjects:  (params)        => api.get('/get-data/snowflake/objects', { ..._GD_SF, params }),
  sfColumns:  (object)        => api.get('/get-data/snowflake/columns', { ..._GD_SF, params: { object } }),
  validate:   (sql, viewName) => api.post('/get-data/snowflake/validate', { sql, view_name: viewName || null }, _GD_SF),
  preview:    (body)          => api.post('/get-data/snowflake/preview', body, _GD_SF),
  listViews:  ()              => api.get('/get-data/snowflake/views', _GD_SF),
  getView:    (name)          => api.get(`/get-data/snowflake/views/${encodeURIComponent(name)}`, _GD_SF),
  saveView:   (body)          => api.post('/get-data/snowflake/views', body, _GD_SF),
  dropView:   (name)          => api.delete(`/get-data/snowflake/views/${encodeURIComponent(name)}`, _GD_SF),
  listJobs:   ()              => api.get('/get-data/jobs', _GD),
  getJob:     (id)            => api.get(`/get-data/jobs/${id}`, _GD),
  testJob:    (body)          => api.post('/get-data/jobs/test', body, _GD_SF),
  watchCandidates: (source)   => api.get('/get-data/jobs/watch-candidates', { ..._GD_SF, params: { source } }),
  createJob:  (body)          => api.post('/get-data/jobs', body, _GD),
  updateJob:  (id, body)      => api.put(`/get-data/jobs/${id}`, body, _GD),
  // What a job would load into and what is there now (read only): {table, state, rows, needs_confirm, ok, message}
  targetCheck: (params)       => api.get('/get-data/jobs/target-check', { ..._GD, params }),
  getSettings:  ()            => api.get('/get-data/settings', _GD),
  saveSettings: (body)        => api.put('/get-data/settings', body, _GD),
  // Sample failure mail now — to `to` (string / list), else the saved FAIL_MAIL_TO list
  testFailMail: (to)          => api.post('/get-data/settings/test-mail', { to: to || null }, { ..._GD, timeout: 60000 }),
  // Failure Tracker: incidents (report), one incident (any run of it), its review
  failures:      (params)     => api.get('/get-data/failures', { ..._GD, params }),
  failure:       (id)         => api.get(`/get-data/failures/${id}`, _GD),
  reviewFailure: (id, body)   => api.put(`/get-data/failures/${id}`, body, _GD),
  reviewFailures: (body)      => api.put('/get-data/failures', body, _GD),   // { incidents: [...], ...fields }
  enableJob:  (id, enabled)   => api.post(`/get-data/jobs/${id}/enable`, {}, { ..._GD, params: { enabled } }),
  // Job categories (GD_JOB.CATEGORY): move one job ('' = none); rename one on every job in it
  setJobCategory: (id, category) => api.post(`/get-data/jobs/${id}/category`, { category: category || '' }, _GD),
  renameCategory: (from, to)  => api.post('/get-data/jobs/categories/rename', { old: from, new: to || '' }, _GD),
  deleteJob:  (id, dropTable, confirmTable) => api.delete(`/get-data/jobs/${id}`,
    { ..._GD, params: { drop_table: !!dropTable, ...(confirmTable ? { confirm_table: confirmTable } : {}) } }),
  runJob:     (id, fullReload) => api.post(`/get-data/jobs/${id}/run`, {}, { ..._GD, params: { full_reload: !!fullReload } }),
  listRuns:   (params)        => api.get('/get-data/runs', { ..._GD, params }),
  getRun:     (id)            => api.get(`/get-data/runs/${id}`, _GD),
  stopRun:    (id)            => api.post(`/get-data/runs/${id}/stop`, {}, _GD),
  // Keep archive copies (<TABLE>__ARCH): list, one job's columns / dates, one date, two dates compared
  archives:       ()               => api.get('/get-data/archive', _GD),
  archiveMeta:    (jobId)          => api.get(`/get-data/archive/${jobId}`, { ..._GD, timeout: 120000 }),
  archiveDays:    (jobId, params)  => api.get(`/get-data/archive/${jobId}/days`, { ..._GD, params, timeout: 120000 }),
  archiveDay:     (jobId, params)  => api.get(`/get-data/archive/${jobId}/day`, { ..._GD, params, timeout: 120000 }),
  archiveCompare: (jobId, params)  => api.get(`/get-data/archive/${jobId}/compare`, { ..._GD, params, timeout: 300000 }),
  // Keep change history: what each load changed. params: {date_from, date_to | key, cols, q, sort_key, sort_dir}
  changes:        (jobId, params)  => api.get(`/get-data/changes/${jobId}`, { ..._GD, params, timeout: 120000 }),
})
export const getDataChangesExport = (jobId, params) =>
  api.get(`/get-data/changes/${jobId}/export`, { quiet: true, params, responseType: 'blob', timeout: 600000 })
// A file, not { success, data } — outside the check above. params: {date} or {a, b, keys, measures}
export const getDataArchiveExport = (jobId, params) =>
  api.get(`/get-data/archive/${jobId}/export`, { quiet: true, params, responseType: 'blob', timeout: 600000 })

// ============== Maintenance (superadmin only) ==============
export const maintenanceAPI = {
  tempdbStatus:    ()          => api.get('/maintenance/tempdb/status'),
  tempdbSize:      ()          => api.get('/maintenance/tempdb/size'),
  tempdbHistory:   ()          => api.get('/maintenance/tempdb/history'),
  tempdbSessions:  ()          => api.get('/maintenance/tempdb/sessions'),
  tempdbCleanup:   (dryRun=false) =>
    api.post('/maintenance/tempdb/cleanup', null, { params: { dry_run: dryRun } }),
  tempdbAggressiveShrink: ()   => bg.post('/maintenance/tempdb/aggressive-shrink', null, { timeout: 600000 }),
  tempdbClearAlert: ()         => api.post('/maintenance/tempdb/alert/clear'),
  tempdbLongTransactions: ()   => api.get('/maintenance/tempdb/long-transactions'),
  tempdbKillSession: (sid)     => api.post(`/maintenance/tempdb/kill-session/${sid}`),

  // Database file maintenance (Rep_Data log + data files, Claude DB)
  dbFiles:           ()                         => api.get('/maintenance/db/files'),
  dbCheckpoint:      (db)                       => api.post(`/maintenance/db/${encodeURIComponent(db)}/checkpoint`),
  dbShrinkLog:       (db, targetMb=4096)        => bg.post(`/maintenance/db/${encodeURIComponent(db)}/shrink-log`, null, { params: { target_mb: targetMb }, timeout: 600000 }),
  dbShrinkData:      (db, fileName, targetMb)   => api.post(`/maintenance/db/${encodeURIComponent(db)}/shrink-data`, null, { params: { file_name: fileName, target_mb: targetMb }, timeout: 900000 }),
  dbSetRecovery:     (db, model, confirm=true)  => api.post(`/maintenance/db/${encodeURIComponent(db)}/recovery`, null, { params: { model, confirm } }),
  dbBackupLog:       (db, backupPath)           => bg.post(`/maintenance/db/${encodeURIComponent(db)}/backup-log`, null, { params: { backup_path: backupPath }, timeout: 600000 }),
  dbClearLogBackupWait: (db, targetMb=4096)     => bg.post(`/maintenance/db/${encodeURIComponent(db)}/clear-log-backup-wait`, null, { params: { target_mb: targetMb }, timeout: 600000 }),
  dbSetLogMaxsize:   (db, maxMb)                => api.post(`/maintenance/db/${encodeURIComponent(db)}/set-log-maxsize`, null, { params: { max_mb: maxMb } }),
  diskSpace:         ()                         => api.get('/maintenance/disk'),
  reclaimAll:        ()                         => bg.post('/maintenance/reclaim-all', null, { timeout: 900000 }),

  // Transactional-data reset (Settings → Danger Zone)
  resetPreview:      (includeMsaTracking=false) =>
    api.get('/maintenance/reset/preview', { params: { include_msa_tracking: includeMsaTracking } }),
  resetTransactionalData: (includeMsaTracking=false) =>
    bg.post('/maintenance/reset/transactional-data',
      { confirm: 'RESET', include_msa_tracking: includeMsaTracking },
      { timeout: 900000 }),
}

// ============== Report Generation hub (scheduled/manual/event reports) ======
export const reportGenAPI = {
  list:        ()             => api.get('/report-gen/reports'),
  get:         (id)           => api.get(`/report-gen/reports/${id}`),
  create:      (body)         => api.post('/report-gen/reports', body),
  update:      (id, body)     => api.put(`/report-gen/reports/${id}`, body),
  toggle:      (id, enabled)  => api.post(`/report-gen/reports/${id}/toggle`, { enabled }),
  duplicate:   (id)           => api.post(`/report-gen/reports/${id}/duplicate`),
  remove:      (id)           => api.delete(`/report-gen/reports/${id}`),
  runNow:      (id, params=null) => api.post(`/report-gen/reports/${id}/run`, params ? { params } : {}),
  cancel:      (id)           => api.post(`/report-gen/reports/${id}/cancel`),
  runs:        (id, limit=50) => api.get(`/report-gen/reports/${id}/runs`, { params: { limit } }),
  deleteRun:   (id, runId)    => api.delete(`/report-gen/reports/${id}/runs/${runId}`),
  bulkDeleteRuns: (id, runIds) => api.post(`/report-gen/reports/${id}/runs/bulk-delete`, { run_ids: runIds }),
  codeSteps:   ()             => api.get('/report-gen/code-steps'),
  procedures:  (search='')    => api.get('/report-gen/procedures', { params: { search } }),
  procParams:  (name)         => api.get('/report-gen/proc-params', { params: { name } }),
  events:      ()             => api.get('/report-gen/events'),
  status:      ()             => api.get('/report-gen/status'),
}

// ============== Hold Dashboard (HOLD_QTY review across angles) ==============
export const holdDashboardAPI = {
  // params: { alloc_type: 'FRESH'|'GRT'|'LEGACY' } (optional typed filter)
  summary:        (params) => api.get('/hold-dashboard/summary', { params }),
  byStore:        (params) => api.get('/hold-dashboard/by-store', { params }),
  byRdc:          (params) => api.get('/hold-dashboard/by-rdc', { params }),
  byArticle:      (params) => api.get('/hold-dashboard/by-article', { params }),
  byStatus:       (params) => api.get('/hold-dashboard/by-status', { params }),
  byAge:          (params) => api.get('/hold-dashboard/by-age', { params }),
  timeline:       (params) => api.get('/hold-dashboard/timeline', { params }),
  detail:         (params) => api.get('/hold-dashboard/detail', { params }),
  detailExport:   (params) => api.get('/hold-dashboard/detail/export', {
                                params,
                                responseType: 'blob',
                                timeout: 10 * 60 * 1000,
                              }),
  reconciliation: () => api.get('/hold-dashboard/reconciliation'),

  // Adhoc clear-hold — cancel or release stock from a hold row. Triggers
  // an MSA HOLD_QTY/FNL_Q resync for the affected (RDC, ARTICLE) keys so
  // released qty becomes allocatable without a full MSA run.
  clearHold:      (payload)     => bg.post('/hold-dashboard/clear-hold', payload,
                                      { timeout: 10 * 60 * 1000 }),
  clearHoldFile:  (file, reason) => {
    const fd = new FormData()
    fd.append('file', file)
    const params = reason ? { reason } : {}
    return bg.post('/hold-dashboard/clear-hold-file', fd, {
      params, headers: { 'Content-Type': 'multipart/form-data' },
      timeout: 10 * 60 * 1000,
    })
  },

  // Adhoc revise-hold — increase HOLD_REM on existing tracker rows.
  // Re-opens a closed row if matched. Same MSA resync as clearHold.
  reviseHold:     (payload) => bg.post('/hold-dashboard/revise-hold', payload,
                                  { timeout: 10 * 60 * 1000 }),
  reviseHoldFile: (file, reason) => {
    const fd = new FormData()
    fd.append('file', file)
    const params = reason ? { reason } : {}
    return bg.post('/hold-dashboard/revise-hold-file', fd, {
      params, headers: { 'Content-Type': 'multipart/form-data' },
      timeout: 10 * 60 * 1000,
    })
  },
}

// ============== Pending Allocation (ARS_PEND_ALC) ==============
export const pendAlcAPI = {
  summary:     ()               => api.get('/pend-alc/summary'),
  sessions:    ()               => api.get('/pend-alc/sessions'),
  // Pending Trend (2026-11-19): 15–35 s on the live ledger → background calls
  trend:       (params)         => bg.get('/pend-alc/trend', { params, timeout: 600000 }),
  trendRows:   (params)         => bg.get('/pend-alc/trend/rows', { params, timeout: 600000 }),
  trendValues: (params)         => bg.get('/pend-alc/trend/values', { params, timeout: 600000 }),
  detail:      (params = {})    => api.get('/pend-alc/detail', { params }),
  doHistory:   (limit = 100)    => api.get('/pend-alc/do-history', { params: { limit } }),
  // What a DO would do, nothing saved (2026-12-14): overflow lines, pending rows closed, BDC lines cancelled / confirmed
  doPreview:   (payload)        => bg.post('/pend-alc/do-preview', payload, { timeout: 15 * 60 * 1000, quiet: true }),
  doUpdate:    (payload)        => bg.post('/pend-alc/do-update',
    // Accept either a raw rows array (legacy callers) or the full request
    // body { rows, session_id, is_first_chunk, is_last_chunk } (new callers).
    Array.isArray(payload) ? { rows: payload } : payload,
    // Per-chunk SQL is now sub-second after the set-based rewrite, but a
    // 10-min ceiling protects against cold Azure SQL connections and
    // unexpected lock waits on huge uploads.
    { timeout: 10 * 60 * 1000 }),
  bdcPreview:  (params = {})    => api.get('/pend-alc/bdc-preview', { params }),
  // Dispatch-control Gap: pending lines HELD from BDC by the 3 control tables.
  bdcGenerate: (params = {})    => api.post('/pend-alc/bdc-generate', null,
                                    { params, responseType: 'blob', timeout: 300000,
                                      paramsSerializer: { indexes: null } }),
  // Async BDC generate — returns { job_id } immediately. Caller polls
  // asyncJobStatus(job_id) and downloads via asyncJobDownload(job_id) when
  // status === 'completed'. Used by the Generate-BDC modal to escape the
  // 100s Cloudflare edge timeout on large batches.
  bdcGenerateAsync: (params = {}) => api.post('/pend-alc/bdc-generate-async', null,
                                      { params, paramsSerializer: { indexes: null } }),
  // Generate BDC page (2026-11-23): body = { stores, alloc_type, bdc_date, src_rdc, maj_cat }.
  // bdcCheck = each store against the store master + what the BDC takes (writes nothing).
  bdcCheck:         (body)        => api.post('/pend-alc/bdc-generate/check', body, { timeout: 120000, quiet: true }),
  bdcGenerateStart: (body)        => api.post('/pend-alc/bdc-generate-async', body),
  // BDC Hold (the three dispatch-control tables): rules, gap report, history, add / edit / delete
  holdSummary: ()                 => api.get('/pend-alc/bdc-hold/summary', { quiet: true, timeout: 120000 }),
  holdRules:   (kind)             => api.get('/pend-alc/bdc-hold/rules', { params: { kind }, quiet: true, timeout: 120000 }),
  holdGap:     (params = {})      => api.get('/pend-alc/bdc-hold/gap', { params, quiet: true, timeout: 180000 }),
  // gap report rows → Adhoc Close (2026-12-16): keys = [[src_rdc, st_cd, article, session], …];
  // the file is ready for Adhoc Close › Bulk upload, close = straight away (dry_run = check only)
  holdGapAdhocFile:  (keys)       => bg.post('/pend-alc/bdc-hold/gap/adhoc-file', { keys },
                                            { responseType: 'blob', timeout: 10 * 60 * 1000 }),
  holdGapAdhocClose: (body)       => bg.post('/pend-alc/bdc-hold/gap/adhoc-close', body, { timeout: 10 * 60 * 1000 }),
  holdValues:  (kind)             => api.get('/pend-alc/bdc-hold/values', { params: { kind }, quiet: true, timeout: 120000 }),
  holdHistory: ()                 => api.get('/pend-alc/bdc-hold/history', { quiet: true, timeout: 60000 }),
  holdAdd:     (body)             => api.post('/pend-alc/bdc-hold/rules/add', body, { timeout: 120000 }),
  holdEdit:    (body)             => api.post('/pend-alc/bdc-hold/rules/edit', body, { timeout: 120000 }),
  holdDelete:  (body)             => api.post('/pend-alc/bdc-hold/rules/delete', body, { timeout: 120000 }),
  // upload (2026-11-24): the page reads the file; check = dry run row by row, apply = save (checked again)
  holdUploadCheck: (body)         => api.post('/pend-alc/bdc-hold/upload/check', body, { quiet: true, timeout: 180000 }),
  holdUploadApply: (body)         => api.post('/pend-alc/bdc-hold/upload/apply', body, { timeout: 180000 }),
  // BDC Check (2026-11-30): a BDC against SAP ZSTODO5 upload rules — run = background, the page polls checkRun
  checkBdcs:   (days = 14)        => api.get('/pend-alc/bdc-check/bdcs', { params: { days }, quiet: true, timeout: 120000 }),
  checkStart:  (body)             => api.post('/pend-alc/bdc-check/run', body, { timeout: 120000 }),
  checkRuns:   ()                 => api.get('/pend-alc/bdc-check/runs', { quiet: true, timeout: 60000 }),
  checkRun:    (id)               => api.get(`/pend-alc/bdc-check/runs/${id}`, { quiet: true, timeout: 60000 }),
  checkIssues: (id)               => api.get(`/pend-alc/bdc-check/runs/${id}/issues`, { quiet: true, timeout: 300000 }),
  checkExcel:  (id)               => api.get(`/pend-alc/bdc-check/runs/${id}/excel`, { responseType: 'blob', timeout: 300000 }),
  // one store's open pending lines with SEND / HELD / IN OPEN BDC (reads only)
  bdcStoreLines:    (body)        => api.post('/pend-alc/bdc-generate/store-lines', body, { timeout: 120000, quiet: true }),
  asyncJobStatus:   (job_id)      => api.get(`/pend-alc/async-jobs/${job_id}`),
  asyncJobDownload: (job_id)      => api.get(`/pend-alc/async-jobs/${job_id}/download`,
                                      { responseType: 'blob', timeout: 10 * 60 * 1000 }),
  // Async DO upload — same body as doUpdate(), returns { job_id, session_id }.
  // Timeout is generous (10 min) so a single 200K+ row payload (~25 MB) can
  // finish uploading even on a slow connection without axios aborting before
  // the backend returns its synchronous job_id ack.
  doUpdateAsync: (payload)        => api.post('/pend-alc/do-update-async',
                                      Array.isArray(payload) ? { rows: payload } : payload,
                                      { timeout: 10 * 60 * 1000 }),
  bdcHistory:  (params = {})    => api.get('/pend-alc/bdc-history', { params }),
  // Re-download an old BDC's SAP-ready 9-column Excel from history.
  bdcHistoryRedownload: (allocation_number) => api.get('/pend-alc/bdc-history-redownload',
                                        { params: { allocation_number },
                                          responseType: 'blob', timeout: 5 * 60 * 1000 }),
  // Bulk export ARS_BDC_HISTORY rows (CSV) — default Open BDC Report view.
  bdcHistoryExport: (params = {}) => api.get('/pend-alc/bdc-history-export',
                                        { params, responseType: 'blob',
                                          timeout: 5 * 60 * 1000 }),
  // Distinct allocations summary — drives the "Re-download original SAP file"
  // chips on the Open BDC Report regardless of the row-cap on the table.
  bdcHistoryAllocations: (params = {}) => api.get('/pend-alc/bdc-history-allocations',
                                        { params }),
  // Close open BDC (2026-11-27): { allocation_numbers, ids, …filters, remarks, dry_run } — dry run by default.
  bdcClose: (body) => api.post('/pend-alc/bdc-close', body, { timeout: 5 * 60 * 1000 }),
  manualUpload:(payload)        => bg.post('/pend-alc/manual-upload',
    // Accept either a raw rows array (legacy callers) or the full request
    // body { rows, session_id, is_first_chunk, is_last_chunk } (new callers).
    Array.isArray(payload) ? { rows: payload } : payload,
    // The last chunk runs the deferred MSA+grid delta which can take 30-60
    // seconds on big uploads, so allow up to 5 minutes per request before we
    // bail. Avoids indefinite hangs while still catching truly stuck calls.
    { timeout: 5 * 60 * 1000, quiet: true }),
  // Manual upload batches (2026-12-14): what the server holds for a session (batches saved, rows, batches not
  // adjusted), re-apply the MSA / Grid adjustment (a full re-seed: minutes), let the next upload in.
  manualUploadState:   (sid) => api.get(`/pend-alc/manual-upload/${encodeURIComponent(sid)}/state`, { timeout: 60000 }),
  manualUploadReapply: (sid) => bg.post(`/pend-alc/manual-upload/${encodeURIComponent(sid)}/reapply`, {},
    { timeout: 30 * 60 * 1000, quiet: true }),
  manualUploadDone:    (sid) => api.post(`/pend-alc/manual-upload/${encodeURIComponent(sid)}/done`, {}, { timeout: 30000 }),
  // Check before Submit: stock at the SRC_RDC + the store's MAJ_CAT need, per row; writes nothing.
  manualCheck: (payload)        => bg.post('/pend-alc/manual-check', payload,
    { timeout: 5 * 60 * 1000, quiet: true }),
  // Manual Entry approvals (2026-12-11): the page's state, a waiting request checked against today's stock / need,
  // its rows as Excel (the requests themselves: approvalsAPI.r* with module MANUAL_PEND)
  manualApprovalState:   ()   => api.get('/pend-alc/manual-approval/state', { timeout: 60000 }),
  manualApprovalRecheck: (id) => bg.get(`/pend-alc/manual-approval/${id}/recheck`, { timeout: 600000 }),
  manualApprovalRows:    (id) => bg.get(`/pend-alc/manual-approval/${id}/rows.xlsx`, { responseType: 'blob', timeout: 600000 }),
  reco:        (params = {})    => api.get('/pend-alc/reco', { params }),
  // Reconciliation's detail table (shared table, server mode): first 5,000 rows + totals + value lists
  recoRows:    (params = {})    => bg.get('/pend-alc/reco-rows', { params, timeout: 600000 }),
  recoSummary: ()               => bg.get('/pend-alc/reco-summary'),
  // Reconciliation › Session trend: per session allocated, DO / adhoc close by day, pending left
  sessionTrend: (params = {})   => bg.get('/pend-alc/session-trend', { params, timeout: 600000 }),
  // Excel export — same filter params as /reco. Used by the per-tile export
  // buttons on the Reconciliation page.
  recoExport:  (params = {})    => bg.get('/pend-alc/reco-export',
                                    { params, responseType: 'blob',
                                      timeout: 10 * 60 * 1000 }),

  // Pending vs MSA gap report — open pending qty whose MSA stock pool is
  // missing (NO_MSA) or smaller than the pending (SHORT). gap = how much
  // pending qty isn't covered. Drives the gap section on Reconciliation.
  pendVsMsaGap:       (params = {}) => bg.get('/pend-alc/pend-vs-msa-gap',
                                          { params, timeout: 5 * 60 * 1000 }),
  pendVsMsaGapExport: (params = {}) => bg.get('/pend-alc/pend-vs-msa-gap-export',
                                          { params, responseType: 'blob',
                                            timeout: 10 * 60 * 1000 }),
  // the gap as an Adhoc Close upload file (xlsx) / closed straight away (dry_run = check)
  pendVsMsaGapAdhocFile: (params = {}) => bg.get('/pend-alc/pend-vs-msa-gap-adhoc-file',
                                          { params, responseType: 'blob', timeout: 10 * 60 * 1000 }),
  pendVsMsaGapClose:  (payload)     => bg.post('/pend-alc/pend-vs-msa-gap-close', payload,
                                          { timeout: 10 * 60 * 1000 }),

  // Store BDC schedule (Mon-Sat per store)
  scheduleList:        ()                    => api.get('/pend-alc/schedule'),
  // where the page's columns come from (schedule table, store master) + each one's last change
  scheduleSources:     ()                    => api.get('/pend-alc/schedule/sources'),
  scheduleStoresFor:   (date)                => api.get('/pend-alc/schedule/stores-for-date', { params: { date } }),
  scheduleUpsert:      (rows, opts = {})     => api.post('/pend-alc/schedule',
                                                  { rows, source: opts.source || 'API', note: opts.note || null }),
  scheduleDelete:      (st_cd, opts = {})    => api.delete(`/pend-alc/schedule/${encodeURIComponent(st_cd)}`,
                                                  { params: { source: opts.source || 'UI', ...(opts.note ? { note: opts.note } : {}) } }),
  scheduleAudit:       (params = {})         => api.get('/pend-alc/schedule/audit', { params }),

  // Operations log + revert (BDC / DO / MANUAL)
  operationsList:      (params = {})         => api.get('/pend-alc/operations', { params }),
  operationsPreview:   (op_id)               => api.post(`/pend-alc/operations/${op_id}/preview-revert`),
  operationsRevert:    (op_id, note)         => api.post(`/pend-alc/operations/${op_id}/revert`,
                                                  { note: note || null },
                                                  // 15-min cap — set-based revert is sub-second, but the
                                                  // post-revert grid + MSA resync passes can take a minute
                                                  // on huge ops, and the default 5-min axios timeout was
                                                  // killing the request mid-flight (backend finished, but
                                                  // the UI never saw the response so the success toast
                                                  // never fired).
                                                  { params: { confirm: true }, timeout: 15 * 60 * 1000 }),
  // Async revert — returns { job_id } immediately, frontend polls asyncJobStatus.
  operationsRevertAsync: (op_id, note)       => api.post(`/pend-alc/operations/${op_id}/revert-async`,
                                                  { note: note || null },
                                                  { params: { confirm: true }, timeout: 60 * 1000 }),
  operationsBackfillBdc: (confirm = false)   => api.post('/pend-alc/operations/backfill-bdc',
                                                  null, { params: { confirm } }),
  // One-shot cleanup of orphan OPEN BDC_HISTORY rows (those whose
  // PEND_ALC has already closed). confirm=false previews, confirm=true
  // applies. See close_orphan_open_bdc_history in pend_alc_service.py.
  operationsCloseOrphanBdc: (confirm = false) => api.post('/pend-alc/operations/close-orphan-bdc-history',
                                                  null, { params: { confirm },
                                                          timeout: 10 * 60 * 1000 }),

  // Adhoc Close — flip IS_CLOSED on PEND_ALC rows + CANCEL their open BDC
  // history. Rows may carry session_id (only that session) and qty (only that
  // many pieces); { dry_run: true } checks without writing.
  // Revertable via the same operations log (OP_TYPE='ADHOC_CLOSE').
  closeRows:     (payload)         => bg.post('/pend-alc/close-rows', payload,
                                        { timeout: 10 * 60 * 1000 }),
  // confirmCloseAllStores mirrors the JSON endpoint's guard: rows with a
  // blank ST_CD close EVERY store for the (RDC, ARTICLE), so the backend
  // 400s unless the caller opts in explicitly.
  // dryRun: check the file only — the answer says what would close / be cut, nothing is written.
  closeRowsFile: (file, reason, confirmCloseAllStores = false, dryRun = false) => {
    const fd = new FormData()
    fd.append('file', file)
    const params = {}
    if (reason) params.reason = reason
    if (confirmCloseAllStores) params.confirm_close_all_stores = true
    if (dryRun) params.dry_run = true
    return bg.post('/pend-alc/close-rows-file', fd, {
      params, headers: { 'Content-Type': 'multipart/form-data' },
      timeout: 10 * 60 * 1000,
    })
  },
  // Fill sessions (SESSION_ID is required since 2026-11-26) — read only:
  // rows without a session → one row per session with pending for the key.
  fillSessions:  (payload) => bg.post('/pend-alc/close-rows/fill-sessions', payload,
                                      { timeout: 5 * 60 * 1000 }),
  // the same for a file → Excel back (direct call: X-Fill-Summary header = the counts)
  fillSessionsFile: (file, reason) => {
    const fd = new FormData()
    fd.append('file', file)
    return api.post('/pend-alc/close-rows-file/fill-sessions', fd, {
      params: reason ? { reason } : {}, headers: { 'Content-Type': 'multipart/form-data' },
      responseType: 'blob', timeout: 5 * 60 * 1000,
    })
  },
}

// ============== Daily Activity Log (superadmin) ==============
export const activityLogAPI = {
  get:      (date, opts = {}) => api.get('/activity-log', { params: { date, ...opts } }),
  validate: (data)            => api.post('/activity-log/validate', data),
}

export default api
