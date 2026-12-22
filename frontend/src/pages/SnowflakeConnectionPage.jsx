import { useEffect, useState } from 'react'
import { Database, Save, RefreshCw, Check, AlertCircle, Shield } from 'lucide-react'
import { snowflakeConfigAPI } from '@/services/api'
import { fmtDateTime } from '@/utils/istTime'
import useAuthStore from '@/store/authStore'
import toast from 'react-hot-toast'

const MASK = '********'
const empty = {
  account: '', user: '', auth: 'keypair', private_key_path: '', private_key_pwd: '',
  password: '', role: '', warehouse: '', database: 'V2RETAIL', schema: 'BRONZE', enabled: false,
  has_password: false, has_key_pwd: false, last_status: null, last_message: null, last_verified: null,
  key_path_override: '', server_name: '', shared_key_path: '', key_path_source: 'none',
  key_path_exists: false, key_path_env_source: 'unset', env_file: '',
  schedulers_enabled: true, schedulers_env_source: 'unset', schedulers_running: null,
}

// The single app-wide Snowflake connection. Used by the SAP Snowflake door AND
// the Report Generation scheduler. Rendered inside Settings → Snowflake.
export default function SnowflakeConnectionPage({ embedded = false }) {
  // Saving = App Settings › Snowflake connection (SUPER_ADMIN until ticked in Settings → Roles);
  // testing stays with the ADMIN role, as on the server.
  const can = useAuthStore(s => s.can)
  const canSave = can('APP_SETTINGS', 'SNOWFLAKE')
  const isAdmin = useAuthStore(s => s.isSuperAdmin?.() || s.hasRole?.('ADMIN'))
  const [cfg, setCfg] = useState(empty)
  const [loading, setLoading] = useState(true)
  const [saving, setSaving] = useState(false)
  const [testing, setTesting] = useState(false)
  const [savedSched, setSavedSched] = useState(true)   // SCHEDULERS_ENABLED as saved in .env

  useEffect(() => { load() }, [])

  const load = async () => {
    setLoading(true)
    try {
      const { data } = await snowflakeConfigAPI.getConfig()
      setCfg({ ...empty, ...(data?.data || {}) })
      setSavedSched(data?.data?.schedulers_enabled !== false)
    } catch (e) {
      toast.error(e.response?.data?.detail || 'Failed to load Snowflake config')
    } finally { setLoading(false) }
  }

  const set = (k, v) => setCfg(p => ({ ...p, [k]: v }))

  const save = async (silent = false) => {
    setSaving(true)
    try {
      const payload = {
        account: cfg.account || '', user: cfg.user || '', auth: cfg.auth || 'keypair',
        private_key_path: cfg.private_key_path || '',
        private_key_pwd: cfg.private_key_pwd || '',   // '********' → keep stored
        password: cfg.password || '',                  // '********' → keep stored
        role: cfg.role || '', warehouse: cfg.warehouse || '',
        database: cfg.database || '', schema: cfg.schema || '',
        enabled: !!cfg.enabled,
        schedulers_enabled: !!cfg.schedulers_enabled,   // this server's .env
      }
      const { data } = await snowflakeConfigAPI.saveConfig(payload)
      if (!silent) toast.success(data?.message || 'Saved')
      await load()
    } catch (e) {
      toast.error(e.response?.data?.detail || 'Save failed')
    } finally { setSaving(false) }
  }

  const test = async () => {
    setTesting(true)
    try {
      if (canSave) await save(true)   // persist first so the server tests on-screen values
      const { data } = await snowflakeConfigAPI.test()
      if (data?.success) toast.success(data.message || 'Snowflake connected')
      else toast.error(data?.message || 'Snowflake connection failed')
      await load()
    } catch (e) {
      toast.error(e.response?.data?.detail || 'Test failed')
    } finally { setTesting(false) }
  }

  if (loading) return <div className="flex items-center justify-center h-64"><RefreshCw className="animate-spin text-primary-600" size={32} /></div>

  const ok = String(cfg.last_status || '').toLowerCase() === 'connected'

  return (
    <div className="max-w-3xl space-y-6">
      {!embedded && (
        <div>
          <h1 className="text-2xl font-bold text-gray-900 flex items-center gap-2"><Database size={24} /> Snowflake</h1>
        </div>
      )}

      <div className="card p-6 space-y-5">
        <div>
          <h3 className="font-semibold text-gray-900 text-lg flex items-center gap-2"><Database size={18} /> Snowflake Connection</h3>
          <p className="text-gray-500 text-sm mt-0.5">
            One connection used everywhere Snowflake is read — the SAP module's <b>Snowflake door</b> and the
            <b> Report Generation</b> scheduler. Key-pair (JWT) or password. Read-only usage.
          </p>
        </div>

        <div className="grid grid-cols-2 gap-4">
          <div>
            <label className="label">Account</label>
            <input className="input font-mono" value={cfg.account || ''} disabled={!canSave}
              onChange={e => set('account', e.target.value)} placeholder="iafphkw-hh80816" />
          </div>
          <div>
            <label className="label">User</label>
            <input className="input font-mono" value={cfg.user || ''} disabled={!canSave}
              onChange={e => set('user', e.target.value)} placeholder="SANTOSH" />
          </div>
          <div>
            <label className="label">Auth {!canSave && <span className="text-xs text-gray-400 ml-2">(needs App Settings › Snowflake connection)</span>}</label>
            <select className="input" value={cfg.auth || 'keypair'} disabled={!canSave}
              onChange={e => set('auth', e.target.value)}>
              <option value="keypair">Key-pair (JWT)</option>
              <option value="password">Password</option>
            </select>
          </div>
          <div className="flex items-center pt-6">
            <label className="flex items-center gap-2 cursor-pointer">
              <input type="checkbox" className="w-4 h-4 rounded border-gray-300"
                checked={!!cfg.enabled} disabled={!canSave}
                onChange={e => set('enabled', e.target.checked)} />
              <span className="text-sm text-gray-700">Enable Snowflake</span>
            </label>
          </div>

          <div className="col-span-2 border border-gray-200 rounded-lg px-3 py-2.5 bg-gray-50">
            <div className="flex items-start gap-2">
              <input id="sf-schedulers" type="checkbox" className="w-4 h-4 mt-0.5 rounded border-gray-300"
                checked={!!cfg.schedulers_enabled}
                disabled={!canSave || cfg.schedulers_env_source === 'process'}
                onChange={e => set('schedulers_enabled', e.target.checked)} />
              <label htmlFor="sf-schedulers" className="flex-1 cursor-pointer">
                <span className="text-sm font-medium text-gray-800">
                  Run scheduled jobs on this server{cfg.server_name ? ` (${cfg.server_name})` : ''}
                </span>
                <span className="block text-xs text-gray-500 mt-0.5">
                  Get Data loads, SAP pulls, timed reports, Grid Hierarchy / CONT% dated changes and the TempDB
                  cleaner. Tick it on the prod server only. Saved as <code className="font-mono">SCHEDULERS_ENABLED</code> in
                  this server's backend .env and applied within seconds, no restart. Run now works either way.
                </span>
              </label>
              {cfg.schedulers_running !== null && (
                <span className={`text-xs shrink-0 ${cfg.schedulers_running ? 'text-green-700' : 'text-gray-500'}`}>
                  {cfg.schedulers_running ? 'Running here now' : 'Not running here'}
                </span>
              )}
            </div>
            {cfg.schedulers_env_source === 'process' && (
              <p className="text-xs text-amber-700 mt-1.5">
                Set as an environment variable of the backend process on {cfg.server_name}, so it can't be changed here.
              </p>
            )}
            {!!cfg.schedulers_enabled && !savedSched && (
              <p className="text-xs text-amber-700 bg-amber-50 border border-amber-200 rounded px-2 py-1.5 mt-1.5">
                Only the prod server should run scheduled jobs. Two servers with this ticked race for every job, and the
                one without the right Snowflake key fails it. Save to turn them on here.
              </p>
            )}
          </div>

          {(cfg.auth || 'keypair') === 'keypair' ? (
            <>
              <div className="col-span-2">
                <label className="label">
                  Private key file on this server{cfg.server_name ? <> (<span className="normal-case">{cfg.server_name}</span>)</> : ''}
                </label>
                <input className="input font-mono" value={cfg.private_key_path || ''}
                  disabled={!canSave || cfg.key_path_env_source === 'process'}
                  onChange={e => set('private_key_path', e.target.value)}
                  placeholder="C:\\Users\\santosh.kumar3\\.snowflake\\santosh_rsa.p8" />
                {cfg.key_path_env_source === 'process' ? (
                  <p className="text-xs text-amber-700 bg-amber-50 border border-amber-200 rounded px-2 py-1.5 mt-1.5">
                    Set as an environment variable of the backend process on <b>{cfg.server_name}</b>, so it
                    can't be changed here. Change it where the backend is started.
                  </p>
                ) : cfg.key_path_source === 'env' ? (
                  <p className="text-xs text-gray-500 mt-1">
                    Saved in <code className="font-mono">SNOWFLAKE_PRIVATE_KEY_PATH</code> in this server's
                    backend <code className="font-mono">.env</code>. Each server keeps its own path: open the app
                    on another server to change that server's.
                  </p>
                ) : (
                  <p className="text-xs text-amber-700 bg-amber-50 border border-amber-200 rounded px-2 py-1.5 mt-1.5">
                    <b>{cfg.server_name}</b> has no <code className="font-mono">SNOWFLAKE_PRIVATE_KEY_PATH</code> in its
                    backend .env yet, so it uses the old shared path from the database. Save to keep this path in
                    its .env.
                  </p>
                )}
                {cfg.private_key_path && !cfg.key_path_exists && (
                  <p className="text-xs text-red-700 bg-red-50 border border-red-200 rounded px-2 py-1.5 mt-1.5">
                    File not found on {cfg.server_name || 'this server'}. Snowflake loads from this server will fail
                    until the key file is there or the path is corrected.
                  </p>
                )}
              </div>
              <div>
                <label className="label">Key passphrase (if encrypted)</label>
                <input type="password" className="input" value={cfg.private_key_pwd || ''} disabled={!canSave}
                  onChange={e => set('private_key_pwd', e.target.value)} placeholder="(none)" />
              </div>
            </>
          ) : (
            <div className="col-span-2">
              <label className="label">Password</label>
              <input type="password" className="input" value={cfg.password || ''} disabled={!canSave}
                onChange={e => set('password', e.target.value)} placeholder="••••••••" />
            </div>
          )}

          <div>
            <label className="label">Role</label>
            <input className="input font-mono" value={cfg.role || ''} disabled={!canSave}
              onChange={e => set('role', e.target.value)} placeholder="DATA_PLATFORM_ADMIN" />
          </div>
          <div>
            <label className="label">Warehouse</label>
            <input className="input font-mono" value={cfg.warehouse || ''} disabled={!canSave}
              onChange={e => set('warehouse', e.target.value)} placeholder="COMPUTE_WH" />
          </div>
          <div>
            <label className="label">Default database</label>
            <input className="input font-mono" value={cfg.database || ''} disabled={!canSave}
              onChange={e => set('database', e.target.value)} placeholder="V2RETAIL" />
          </div>
          <div>
            <label className="label">Default schema</label>
            <input className="input font-mono" value={cfg.schema || ''} disabled={!canSave}
              onChange={e => set('schema', e.target.value)} placeholder="BRONZE" />
          </div>
        </div>

        <div className="flex items-center gap-3 pt-4 border-t">
          <button onClick={test} disabled={testing || !isAdmin} className="btn-secondary">
            <RefreshCw size={16} className={testing ? 'animate-spin' : ''} /> Save &amp; Test
          </button>
          <button onClick={() => save()} disabled={saving || !canSave} className="btn-primary"
            title={canSave ? undefined : "You need the 'Snowflake connection' permission on App Settings (Settings → Roles)"}>
            <Save size={16} /> {saving ? 'Saving…' : 'Save Changes'}
          </button>
        </div>

        <p className="text-xs text-gray-400">
          The key file path and "Run scheduled jobs" are saved on this server only (its backend .env); everything
          else here is shared by every ARS server on this database. Secrets are stored encrypted; a secret field shows
          <code> ******** </code> when one is already saved — leave it to keep the stored value.
        </p>
      </div>

      {/* Status */}
      <div className="card p-6">
        <h3 className="font-semibold text-gray-900 text-base flex items-center gap-2 mb-3"><Shield size={18} /> Status</h3>
        <div className={`p-4 rounded-lg flex items-center gap-2 ${ok ? 'bg-green-50 border border-green-200' : 'bg-gray-50 border border-gray-200'}`}>
          {ok ? <Check size={18} className="text-green-600" /> : <AlertCircle size={18} className="text-gray-400" />}
          <span className={ok ? 'text-green-700 font-medium' : 'text-gray-600'}>
            {cfg.last_status || 'Not Verified'}{cfg.last_message ? ` — ${cfg.last_message}` : ''}
          </span>
        </div>
        {cfg.last_verified && <p className="text-xs text-gray-400 mt-2">Last verified {fmtDateTime(cfg.last_verified)}</p>}
      </div>
    </div>
  )
}
