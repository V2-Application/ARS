/**
 * ReportGenerationPage — the Report Generation hub.
 * A report = ordered steps (SQL procedures + code steps) with a trigger
 * (schedule | event | manual) and an output (folder | snowflake | both).
 * List existing reports, generate on-demand, and create/edit definitions.
 */
import { useState, useEffect, useRef, Fragment } from 'react'
import { reportGenAPI, snowflakeConfigAPI } from '@/services/api'
import { confirmDialog } from '@/components/ui/ConfirmDialog'
import useAuthStore from '@/store/authStore'
import toast from 'react-hot-toast'
import {
  FileText, RefreshCw, Plus, Play, Trash2, Pencil, Clock, Link2,
  MousePointerClick, X, CheckCircle, AlertTriangle, Loader2, ChevronDown, GripVertical,
  Mail, Scissors, CalendarClock, Zap, Hand, LayoutList, FolderOutput, Database,
  Square, MessageCircle, MessageSquare, Copy, Info, SlidersHorizontal, Table2,
} from 'lucide-react'
import { C } from '@/theme/colors'
import { fmtDateTime } from '@/utils/istTime'

const RG_PAGE = 'PAGE_REPORT_GENERATION'

const EMPTY_FORM = {
  report_id: null, name: '', description: '', steps: [],
  output_type: 'folder', base_dir: '', file_format: 'csv', folder_per_run: true,
  trigger_type: 'manual', schedule_config: { freq: 'daily', times: ['07:00'], weekdays: [0, 1, 2, 3, 4], days: [1], every_n_hours: 2, start: '12:00', end: '23:00', datetime: '' },
  trigger_event: 'listing.approved', enabled: true,
  split_config: {
    enabled: false, method: 'product', max_rows: 1000000,
    product_hierarchy: ['SEG', 'DIV', 'SUB_DIV', 'MAJ_CAT'],
    store_hierarchy: ['ZONE', 'REG', 'STORE'],
  },
  email_config: {
    enabled: false, to: [], cc: [], bcc: [], subject: '', body: '',
    attach_format: 'xlsx', attach_scope: 'all', zip: false, notify_on_fail: false,
  },
  snowflake_config: { database: '', schema: '', warehouse: '', direct: false, cleanup_after_upload: true, targets: [] },
  whatsapp_config: { enabled: false, to: [], message: 'Report {report} is ready — {rows} rows.', attach: true, attach_format: 'xlsx', template: '' },
  sms_config: { enabled: false, to: [], message: 'ARS {report}: {status}, {rows} rows on {when}' },
  sqltable_config: {
    enabled: false, schema: 'dbo', table_prefix: 'ARS_RPT_',
    retention_days: 5, add_session_col: true, skip_files: true,
  },
}

const statusColor = (s) => ({
  completed: C.green, failed: C.red, running: C.primary,
  partial: C.amber, skipped: C.amber, cancelled: C.amber, pending: C.textMuted,
}[s] || C.textMuted)

const statusIcon = (s, size = 12) => {
  const st = { color: statusColor(s) }
  if (s === 'running') return <Loader2 size={size} style={st} className="spin" />
  if (s === 'completed') return <CheckCircle size={size} style={st} />
  if (s === 'failed') return <AlertTriangle size={size} style={st} />
  if (s === 'partial') return <AlertTriangle size={size} style={st} />
  if (s === 'cancelled') return <Square size={size} style={st} />
  return <Clock size={size} style={st} />
}

export default function ReportGenerationPage() {
  // Settings → Roles › Reports › Report Generation — backend report_gen.py checks the same
  const can = useAuthStore(s => s.can)
  const acc = {
    create: can(RG_PAGE, 'CREATE'), edit: can(RG_PAGE, 'EDIT'), del: can(RG_PAGE, 'DELETE'),
    status: can(RG_PAGE, 'STATUS'), run: can(RG_PAGE, 'RUN'),
  }
  const [reports, setReports] = useState([])
  const [loading, setLoading] = useState(false)
  const [codeSteps, setCodeSteps] = useState([])
  const [procs, setProcs] = useState([])
  const [events, setEvents] = useState([])
  const [sched, setSched] = useState(null)        // scheduler status (running/queued)
  const [form, setForm] = useState(null)          // null = form hidden
  const [expanded, setExpanded] = useState(null)  // report_id whose runs show
  const [filter, setFilter] = useState('all')      // all|schedule|event|manual|enabled
  const [runs, setRuns] = useState({})            // report_id -> runs[]
  const [newProc, setNewProc] = useState('')
  const [runCfg, setRunCfg] = useState(null)      // {id,name,steps} → run-with-parameters popup
  const [sfDefaults, setSfDefaults] = useState({ database: '', schema: '', warehouse: '' })  // Settings → Snowflake connection
  const pollRef = useRef(null)

  const load = async () => {
    setLoading(true)
    try {
      const { data } = await reportGenAPI.list()
      setReports(data?.data || [])
    } catch { toast.error('Failed to load reports') }
    finally { setLoading(false) }
    reportGenAPI.status().then(({ data }) => setSched(data?.data || null)).catch(() => {})
  }

  useEffect(() => {
    load()
    reportGenAPI.codeSteps().then(({ data }) => setCodeSteps(data?.data || [])).catch(() => {})
    reportGenAPI.procedures().then(({ data }) => setProcs(data?.data || [])).catch(() => {})
    reportGenAPI.events().then(({ data }) => setEvents(data?.data || [])).catch(() => {})
    // Snowflake connection defaults (Settings → Snowflake) — used to default the
    // report's Snowflake DB/schema/warehouse so they don't have to be retyped.
    snowflakeConfigAPI.getConfig()
      .then(({ data }) => { const c = data?.data || {}; setSfDefaults({ database: c.database || '', schema: c.schema || '', warehouse: c.warehouse || '' }) })
      .catch(() => {})
    pollRef.current = setInterval(load, 5000)
    return () => clearInterval(pollRef.current)
  }, [])

  const openRuns = async (id) => {
    if (expanded === id) { setExpanded(null); return }
    setExpanded(id)
    try {
      const { data } = await reportGenAPI.runs(id)
      setRuns(r => ({ ...r, [id]: data?.data || [] }))
    } catch { toast.error('Failed to load runs') }
  }

  // `params` (optional) overrides step variables for THIS run only — the saved
  // report definition is untouched.
  const generate = async (id, params = null) => {
    try {
      await reportGenAPI.runNow(id, params)
      toast.success(params ? 'Report queued with your parameters' : 'Report queued')
      setRunCfg(null)
      setTimeout(load, 800)
    } catch (e) { toast.error(e?.response?.data?.detail || 'Could not queue report') }
  }

  // Open the "run with parameters" popup: pull the report's steps so the dialog
  // can show each proc's current variables as editable defaults.
  const openRunParams = async (r) => {
    let steps = Array.isArray(r.STEPS) ? r.STEPS : []
    if (!steps.length) {
      try {
        const { data } = await reportGenAPI.get(r.REPORT_ID)
        const d = data?.data || {}
        steps = Array.isArray(d.STEPS) ? d.STEPS : JSON.parse(d.STEPS || '[]')
      } catch { toast.error('Could not load report steps'); return }
    }
    setRunCfg({ id: r.REPORT_ID, name: r.NAME || `#${r.REPORT_ID}`, steps })
  }

  const stop = async (id) => {
    try {
      const { data } = await reportGenAPI.cancel(id)
      toast(data?.success ? 'Stopping report…' : (data?.message || 'Not running'))
      setTimeout(load, 800)
    } catch { toast.error('Could not stop report') }
  }

  const removeRun = async (reportId, runId) => {
    if (!await confirmDialog({
      tone: 'danger',
      title: 'Delete this run from history?',
      body: 'Its per-run export folder is removed from disk too.',
      confirmLabel: 'Delete run',
    })) return
    try {
      await reportGenAPI.deleteRun(reportId, runId)
      toast.success('Run deleted')
      const { data } = await reportGenAPI.runs(reportId)
      setRuns(r => ({ ...r, [reportId]: data?.data || [] }))
      load()
    } catch (e) { toast.error(e?.response?.data?.detail || 'Delete failed') }
  }

  const removeRuns = async (reportId, runIds) => {
    if (!runIds.length) return
    if (!await confirmDialog({
      tone: 'danger',
      title: `Delete ${runIds.length} run(s) from history?`,
      body: 'Their per-run export folders are removed from disk too.',
      confirmLabel: `Delete ${runIds.length} run(s)`,
    })) return
    try {
      const { data } = await reportGenAPI.bulkDeleteRuns(reportId, runIds)
      toast.success(data?.message || `Deleted ${runIds.length} run(s)`)
      const { data: rd } = await reportGenAPI.runs(reportId)
      setRuns(r => ({ ...r, [reportId]: rd?.data || [] }))
      load()
    } catch (e) { toast.error(e?.response?.data?.detail || 'Delete failed') }
  }

  const toggle = async (r) => {
    try { await reportGenAPI.toggle(r.REPORT_ID, !r.ENABLED); load() }
    catch { toast.error('Toggle failed') }
  }

  const remove = async (id) => {
    if (!await confirmDialog({
      tone: 'danger',
      title: 'Delete this report?',
      body: 'Its steps, schedule and run history go with it. Files already exported stay on disk.',
      confirmLabel: 'Delete report',
    })) return
    try { await reportGenAPI.remove(id); toast.success('Deleted'); load() }
    catch { toast.error('Delete failed') }
  }

  const duplicate = async (id) => {
    try {
      const { data } = await reportGenAPI.duplicate(id)
      toast.success(`Duplicated → "${data?.data?.name || 'copy'}" (disabled, review & enable)`)
      await load()
    } catch (e) { toast.error(e?.response?.data?.detail || 'Duplicate failed') }
  }

  const startEdit = (r) => {
    setForm({
      report_id: r.REPORT_ID, name: r.NAME || '', description: r.DESCRIPTION || '',
      steps: Array.isArray(r.STEPS) ? r.STEPS : [],
      output_type: r.OUTPUT_TYPE || 'folder', base_dir: r.BASE_DIR || '',
      file_format: r.FILE_FORMAT || 'csv',
      folder_per_run: r.FOLDER_PER_RUN === undefined ? true : !!r.FOLDER_PER_RUN,
      trigger_type: r.TRIGGER_TYPE || 'manual',
      schedule_config: r.SCHEDULE_CONFIG || EMPTY_FORM.schedule_config,
      trigger_event: r.TRIGGER_EVENT || 'listing.approved',
      enabled: !!r.ENABLED,
      split_config: r.SPLIT_CONFIG || { ...EMPTY_FORM.split_config },
      email_config: r.EMAIL_CONFIG || { ...EMPTY_FORM.email_config },
      snowflake_config: r.SNOWFLAKE_CONFIG || { ...EMPTY_FORM.snowflake_config },
      whatsapp_config: r.WHATSAPP_CONFIG || { ...EMPTY_FORM.whatsapp_config },
      sms_config: r.SMS_CONFIG || { ...EMPTY_FORM.sms_config },
      sqltable_config: { ...EMPTY_FORM.sqltable_config, ...(r.SQLTABLE_CONFIG || {}), skip_files: true },
    })
    // The form opens in a popup — no scrolling needed.
  }

  const addProc = (label) => {
    const name = newProc.trim()
    if (!name) return
    const step = { type: 'sql', name, params: {} }
    if (label && String(label).trim()) step.label = String(label).trim()
    setForm(f => ({ ...f, steps: [...f.steps, step] }))
    setNewProc('')
  }
  const addCode = (name) => {
    if (!name) return
    setForm(f => ({ ...f, steps: [...f.steps, { type: 'code', name, params: {} }] }))
  }
  const addQuery = (name, sql) => {
    if (!name.trim() || !sql.trim()) return toast.error('Give the query a name and SQL')
    setForm(f => ({ ...f, steps: [...f.steps, { type: 'query', name: name.trim(), params: { sql: sql.trim() } }] }))
  }
  const removeStep = (i) =>
    setForm(f => ({ ...f, steps: f.steps.filter((_, idx) => idx !== i) }))

  const save = async () => {
    if (!form.name.trim()) return toast.error('Name is required')
    if (!form.steps.length) return toast.error('Add at least one step')
    const body = {
      name: form.name, description: form.description || null, steps: form.steps,
      output_type: form.output_type, base_dir: form.base_dir || null,
      file_format: form.file_format, folder_per_run: form.folder_per_run,
      trigger_type: form.trigger_type,
      schedule_config: form.trigger_type === 'schedule' ? form.schedule_config : null,
      trigger_event: form.trigger_type === 'event' ? form.trigger_event : null,
      enabled: form.enabled,
      split_config: ((['folder', 'both'].includes(form.output_type) || form.email_config?.enabled) && form.split_config?.enabled)
        ? form.split_config : null,
      email_config: form.email_config?.enabled ? form.email_config : null,
      snowflake_config: ['snowflake', 'both'].includes(form.output_type) ? form.snowflake_config : null,
      whatsapp_config: form.whatsapp_config?.enabled ? form.whatsapp_config : null,
      sms_config: form.sms_config?.enabled ? form.sms_config : null,
      sqltable_config: form.sqltable_config?.enabled
        ? { ...form.sqltable_config, skip_files: true } : null,
    }
    try {
      if (form.report_id) { await reportGenAPI.update(form.report_id, body); toast.success('Report updated') }
      else { await reportGenAPI.create(body); toast.success('Report created') }
      setForm(null); load()
    } catch (e) { toast.error(e?.response?.data?.detail || 'Save failed') }
  }

  const triggerBadge = (r) => {
    if (r.TRIGGER_TYPE === 'schedule') {
      const c = r.SCHEDULE_CONFIG || {}
      const times = (c.times && c.times.length) ? c.times.join('/') : (c.time || '')
      const DOW = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun']
      const wdays = (c.weekdays && c.weekdays.length ? c.weekdays : (c.weekday != null ? [c.weekday] : []))
        .map(i => DOW[i]).join(',')
      const mdays = (c.days && c.days.length ? c.days : (c.day != null ? [c.day] : [])).join(',')
      const label =
        c.freq === 'every_n_hours' ? `Every ${c.every_n_hours}h${c.start && c.end ? ` ${c.start}–${c.end}` : ''}`
        : c.freq === 'once' ? `Once ${fmtDateTime(c.datetime, { seconds: false })}`
        : c.freq === 'weekly' ? `${wdays} ${times}`
        : c.freq === 'monthly' ? `Monthly d${mdays} ${times}`
        : `Daily ${times}`
      return <Badge icon={<Clock size={11} />} text={label} bg={C.primaryLight} fg={C.primary} />
    }
    if (r.TRIGGER_TYPE === 'event') {
      const ev = events.find(e => e.event === r.TRIGGER_EVENT)
      return <Badge icon={<Link2 size={11} />} text={`On ${ev?.label || r.TRIGGER_EVENT}`} bg="#f1f5f9" fg={C.textSub} />
    }
    return <Badge icon={<MousePointerClick size={11} />} text="Manual only" bg="#f1f5f9" fg={C.textSub} />
  }

  const stats = {
    total: reports.length,
    scheduled: reports.filter(r => r.TRIGGER_TYPE === 'schedule').length,
    event: reports.filter(r => r.TRIGGER_TYPE === 'event').length,
    manual: reports.filter(r => r.TRIGGER_TYPE === 'manual').length,
    enabled: reports.filter(r => r.ENABLED).length,
  }
  const matchesFilter = (r) => filter === 'all'
    || (filter === 'enabled' ? !!r.ENABLED : r.TRIGGER_TYPE === filter)
  const filteredReports = reports.filter(matchesFilter)
  const runningIds = new Set(sched?.running_report_ids || [])
  // Clicking a card toggles that filter on/off.
  const cardFilter = (key) => setFilter(f => (f === key ? 'all' : key))

  return (
    <div style={{ color: C.text }}>
      {/* Header bar */}
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', marginBottom: 18 }}>
        <div style={{ display: 'flex', gap: 12, alignItems: 'center' }}>
          <div style={{ width: 40, height: 40, borderRadius: 10, background: C.primaryLight,
                        display: 'flex', alignItems: 'center', justifyContent: 'center' }}>
            <FileText size={20} color={C.primary} />
          </div>
          <div>
            <h1 style={{ fontSize: 19, fontWeight: 800, margin: 0, display: 'flex', alignItems: 'center', gap: 10 }}>
              Report Generation
              {sched && (sched.running_count > 0 || sched.queued_count > 0) && (
                <span style={{ display: 'inline-flex', alignItems: 'center', gap: 5, fontSize: 11, fontWeight: 700,
                               padding: '2px 9px', borderRadius: 20, background: C.primaryLight, color: C.primary }}>
                  <Loader2 size={11} className="spin" />
                  {sched.running_count} running · {sched.queued_count} queued
                </span>
              )}
            </h1>
            <p style={{ margin: '2px 0 0', fontSize: 12.5, color: C.textMuted }}>
              Build, schedule, and deliver data reports — stored procedures, SQL, and code.
            </p>
          </div>
        </div>
        <div style={{ display: 'flex', gap: 8 }}>
          <button onClick={load} style={btn()}>
            <RefreshCw size={12} className={loading ? 'spin' : ''} /> Refresh
          </button>
          {acc.create && (
            <button onClick={() => setForm({ ...EMPTY_FORM })} style={btn(C.primary, '#fff')}>
              <Plus size={12} /> New report
            </button>
          )}
        </div>
      </div>

      {/* Summary stats */}
      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(150px, 1fr))', gap: 12, marginBottom: 18 }}>
        <StatCard icon={<LayoutList size={16} />} label="Total reports" value={stats.total} tint={C.primary} bg={C.primaryLight} active={filter === 'all'} onClick={() => setFilter('all')} />
        <StatCard icon={<CalendarClock size={16} />} label="Scheduled" value={stats.scheduled} tint={C.blue} bg={C.blueBg} active={filter === 'schedule'} onClick={() => cardFilter('schedule')} />
        <StatCard icon={<Zap size={16} />} label="Event-triggered" value={stats.event} tint={C.amber} bg={C.amberBg} active={filter === 'event'} onClick={() => cardFilter('event')} />
        <StatCard icon={<Hand size={16} />} label="Manual" value={stats.manual} tint={C.gray} bg={C.grayBg} active={filter === 'manual'} onClick={() => cardFilter('manual')} />
        <StatCard icon={<CheckCircle size={16} />} label="Enabled" value={stats.enabled} tint={C.green} bg={C.greenBg} active={filter === 'enabled'} onClick={() => cardFilter('enabled')} />
      </div>

      {/* Reports table */}
      <div style={{ background: C.cardBg, border: `1px solid ${C.cardBorder}`, borderRadius: 12, overflow: 'hidden' }}>
        <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 12 }}>
          <thead>
            <tr style={{ background: C.headerBg, borderBottom: `1px solid ${C.cardBorder}` }}>
              <th style={th}>Report</th>
              <th style={th}>Trigger</th>
              <th style={th}>Output</th>
              <th style={th}>Last run</th>
              <th style={th}>Enabled</th>
              <th style={{ ...th, textAlign: 'right' }}>Actions</th>
            </tr>
          </thead>
          <tbody>
            {filteredReports.length === 0 && (
              <tr><td colSpan={6} style={{ padding: 40, textAlign: 'center', color: C.textMuted }}>
                {reports.length === 0
                  ? <>No reports yet. Click <b>New report</b> to create one.</>
                  : <>No reports match this filter. <button onClick={() => setFilter('all')} style={{ background: 'none', border: 'none', color: C.primary, cursor: 'pointer', textDecoration: 'underline' }}>Show all</button></>}
              </td></tr>
            )}
            {filteredReports.map(r => (
              <Fragment key={r.REPORT_ID}>
                <tr style={{ borderBottom: `1px solid ${C.cardBorder}` }}>
                  <td style={td}>
                    <button onClick={() => openRuns(r.REPORT_ID)}
                      style={{ background: 'none', border: 'none', cursor: 'pointer', padding: 0,
                               display: 'flex', alignItems: 'center', gap: 6, fontWeight: 700, color: C.text }}>
                      <ChevronDown size={13} style={{ transform: expanded === r.REPORT_ID ? 'rotate(180deg)' : 'none' }} />
                      {r.NAME}
                    </button>
                  </td>
                  <td style={td}>{triggerBadge(r)}</td>
                  <td style={td}>
                    <span style={{ display: 'inline-flex', alignItems: 'center', gap: 8 }}>
                      <span style={{ color: C.textSub, textTransform: 'capitalize' }}>{r.OUTPUT_TYPE}</span>
                      {r.SPLIT_CONFIG?.enabled && <Scissors size={13} color={C.textMuted} title="Split into multiple files" />}
                      {r.EMAIL_CONFIG?.enabled && <Mail size={13} color={C.primary} title={`Emailed to ${(r.EMAIL_CONFIG.to || []).join(', ')}`} />}
                      {r.WHATSAPP_CONFIG?.enabled && <MessageCircle size={13} color={C.green} title={`WhatsApp to ${(r.WHATSAPP_CONFIG.to || []).join(', ')}`} />}
                      {r.SMS_CONFIG?.enabled && <MessageSquare size={13} color={C.amber} title={`SMS to ${(r.SMS_CONFIG.to || []).join(', ')}`} />}
                    </span>
                  </td>
                  <td style={td}>
                    {runningIds.has(r.REPORT_ID)
                      ? (() => {
                          const pr = (sched?.progress || {})[r.REPORT_ID] || {}
                          const pct = typeof pr.pct === 'number' ? pr.pct : null
                          return (
                            <div style={{ minWidth: 150 }}>
                              <span style={statusPill('running')}><Loader2 size={11} className="spin" /> running{pct != null ? ` ${pct}%` : ''}</span>
                              {pct != null && (
                                <div style={{ height: 4, background: C.grayBg, borderRadius: 3, marginTop: 4, overflow: 'hidden' }}>
                                  <div style={{ width: `${Math.min(pct, 100)}%`, height: '100%', background: C.primary, transition: 'width .4s' }} />
                                </div>
                              )}
                              {pr.step && <div style={{ fontSize: 10, color: C.textMuted, marginTop: 2 }}>{pr.step}</div>}
                            </div>
                          )
                        })()
                      : r.LAST_STATUS
                        ? <span style={statusPill(r.LAST_STATUS)}>{statusIcon(r.LAST_STATUS, 11)} {r.LAST_STATUS}</span>
                        : <span style={{ color: C.textMuted }}>Never</span>}
                  </td>
                  <td style={td}>
                    <button onClick={() => toggle(r)} disabled={!acc.status}
                      title={!acc.status ? 'Needs Active / Inactive on Report Generation (Settings → Roles)' : r.ENABLED ? 'Disable' : 'Enable'}
                      style={{ background: 'none', border: 'none', cursor: acc.status ? 'pointer' : 'default',
                               color: r.ENABLED ? C.green : C.textMuted, fontWeight: 700 }}>
                      {r.ENABLED ? 'On' : 'Off'}
                    </button>
                  </td>
                  <td style={{ ...td, textAlign: 'right' }}>
                    <div style={{ display: 'flex', gap: 6, justifyContent: 'flex-end' }}>
                      {acc.run && (runningIds.has(r.REPORT_ID)
                        ? <button onClick={() => stop(r.REPORT_ID)} title="Stop this run" style={iconBtn(C.red)}><Square size={13} fill={C.red} /></button>
                        : <>
                            <button onClick={() => generate(r.REPORT_ID)} title="Generate now (saved parameters)" style={iconBtn(C.primary)}><Play size={13} /></button>
                            <button onClick={() => openRunParams(r)} title="Run with parameters (this run only — doesn't change the report)" style={iconBtn(C.textSub)}><SlidersHorizontal size={13} /></button>
                          </>)}
                      {acc.edit && <button onClick={() => startEdit(r)} title="Edit" style={iconBtn(C.textSub)}><Pencil size={13} /></button>}
                      {acc.create && <button onClick={() => duplicate(r.REPORT_ID)} title="Duplicate (creates a disabled copy)" style={iconBtn(C.textSub)}><Copy size={13} /></button>}
                      {acc.del && <button onClick={() => remove(r.REPORT_ID)} title="Delete" style={iconBtn(C.red)}><Trash2 size={13} /></button>}
                    </div>
                  </td>
                </tr>
                {expanded === r.REPORT_ID && (
                  <tr style={{ background: '#f8fafc' }}>
                    <td colSpan={6} style={{ padding: '12px 16px' }}>
                      <RunHistory runs={runs[r.REPORT_ID]} onStop={acc.run ? () => stop(r.REPORT_ID) : null}
                        onDelete={acc.del ? (runId) => removeRun(r.REPORT_ID, runId) : null}
                        onBulkDelete={acc.del ? (runIds) => removeRuns(r.REPORT_ID, runIds) : null} />
                    </td>
                  </tr>
                )}
              </Fragment>
            ))}
          </tbody>
        </table>
      </div>

      {/* Create / edit form — opens as a popup so the report list stays put */}
      {form && (
        <Modal title={form.report_id ? 'Edit report' : 'New report'} onClose={() => setForm(null)}>
          <ReportForm
            form={form} setForm={setForm} codeSteps={codeSteps} events={events} procs={procs}
            newProc={newProc} setNewProc={setNewProc} sfDefaults={sfDefaults}
            addProc={addProc} addCode={addCode} addQuery={addQuery} removeStep={removeStep}
            onSave={save} onCancel={() => setForm(null)}
          />
        </Modal>
      )}

      {/* Run with parameters — override this run's variables without editing */}
      {runCfg && (
        <Modal title={`Run “${runCfg.name}” with parameters`} onClose={() => setRunCfg(null)} width={720}>
          <RunParamsDialog cfg={runCfg} onCancel={() => setRunCfg(null)}
                           onRun={(params) => generate(runCfg.id, params)} />
        </Modal>
      )}

      <style>{`.spin { animation: spin 1s linear infinite; } @keyframes spin { to { transform: rotate(360deg); } }`}</style>
    </div>
  )
}

function RunHistory({ runs, onStop, onDelete, onBulkDelete }) {
  const [sel, setSel] = useState(() => new Set())
  const [openDetail, setOpenDetail] = useState(() => new Set())
  const toggleDetail = (id) => setOpenDetail(s => { const n = new Set(s); n.has(id) ? n.delete(id) : n.add(id); return n })
  if (!runs) return <div style={{ color: C.textMuted, fontSize: 11 }}>Loading runs…</div>
  if (!runs.length) return <div style={{ color: C.textMuted, fontSize: 11 }}>No runs yet.</div>
  const deletable = runs.filter(r => r.STATUS !== 'running')
  const allSelected = deletable.length > 0 && deletable.every(r => sel.has(r.RUN_ID))
  const toggle = (id) => setSel(s => { const n = new Set(s); n.has(id) ? n.delete(id) : n.add(id); return n })
  const toggleAll = () => setSel(allSelected ? new Set() : new Set(deletable.map(r => r.RUN_ID)))
  const bulk = () => { onBulkDelete([...sel]); setSel(new Set()) }
  return (
    <>
      {onBulkDelete && sel.size > 0 && (
        <div style={{ display: 'flex', alignItems: 'center', gap: 10, marginBottom: 8 }}>
          <button onClick={bulk} style={btn(C.red, '#fff')}><Trash2 size={12} /> Delete selected ({sel.size})</button>
          <button onClick={() => setSel(new Set())} style={btn()}>Clear</button>
        </div>
      )}
      <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 11 }}>
      <thead>
        <tr style={{ color: C.textMuted }}>
          <th style={{ ...th, fontSize: 10, width: 24 }}>
            {onBulkDelete && deletable.length > 0 && (
              <input type="checkbox" checked={allSelected} onChange={toggleAll} title="Select all" style={{ cursor: 'pointer' }} />
            )}
          </th>
          <th style={{ ...th, fontSize: 10 }}>Status</th>
          <th style={{ ...th, fontSize: 10 }}>Trigger</th>
          <th style={{ ...th, fontSize: 10 }}>Session code</th>
          <th style={{ ...th, fontSize: 10, textAlign: 'right' }}>Rows</th>
          <th style={{ ...th, fontSize: 10 }}>Started</th>
          <th style={{ ...th, fontSize: 10 }}>Ended</th>
          <th style={{ ...th, fontSize: 10, textAlign: 'right' }}>Duration</th>
          <th style={{ ...th, fontSize: 10 }}>Folder</th>
          <th style={{ ...th, fontSize: 10 }}></th>
        </tr>
      </thead>
      <tbody>
        {runs.map(run => {
          const errs = Array.isArray(run.ERRORS) ? run.ERRORS : []
          const notes = (Array.isArray(run.FILES) ? run.FILES : []).filter(f => f && (f.target || f.note || f.email || f.delivery))
          const hasDetail = errs.length > 0 || notes.length > 0
          const open = openDetail.has(run.RUN_ID)
          return (
          <Fragment key={run.RUN_ID}>
          <tr style={{ borderTop: `1px solid ${C.cardBorder}`, background: sel.has(run.RUN_ID) ? C.primaryLight : 'transparent' }}>
            <td style={{ ...td, textAlign: 'center' }}>
              {onBulkDelete && run.STATUS !== 'running' && (
                <input type="checkbox" checked={sel.has(run.RUN_ID)} onChange={() => toggle(run.RUN_ID)} style={{ cursor: 'pointer' }} />
              )}
            </td>
            <td style={td}>
              <span style={{ display: 'flex', alignItems: 'center', gap: 5, color: statusColor(run.STATUS), textTransform: 'capitalize' }}>
                {statusIcon(run.STATUS, 11)} {run.STATUS}
                {run.STATUS === 'running' && onStop && (
                  <button onClick={onStop} title="Stop / clear this run"
                    style={{ background: 'none', border: 'none', cursor: 'pointer', color: C.red, padding: 0, marginLeft: 4, display: 'inline-flex' }}>
                    <Square size={11} fill={C.red} />
                  </button>
                )}
              </span>
            </td>
            <td style={{ ...td, color: C.textSub }}>{run.TRIGGER_SOURCE}</td>
            <td style={{ ...td, fontFamily: 'monospace' }}>{run.SESSION_CODE}</td>
            <td style={{ ...td, textAlign: 'right' }}>{(run.ROW_COUNT ?? 0).toLocaleString()}</td>
            <td style={{ ...td, color: C.textMuted }}>{fmtTime(run.STARTED_AT)}</td>
            <td style={{ ...td, color: C.textMuted }}>{fmtTime(run.COMPLETED_AT)}</td>
            <td style={{ ...td, textAlign: 'right', color: C.textSub }}>{fmtDuration(run.DURATION_MS)}</td>
            <td style={{ ...td, fontFamily: 'monospace', color: C.textMuted, maxWidth: 240, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }} title={run.EXPORT_DIR}>{run.EXPORT_DIR || '—'}</td>
            <td style={{ ...td, textAlign: 'right', whiteSpace: 'nowrap' }}>
              {hasDetail && (
                <button onClick={() => toggleDetail(run.RUN_ID)}
                  title={errs.length ? `${errs.length} error(s) — click to view` : 'View details'}
                  style={iconBtn(errs.length ? C.red : C.textSub)}>
                  <Info size={12} />
                </button>
              )}
              {onDelete && run.STATUS !== 'running' && (
                <button onClick={() => onDelete(run.RUN_ID)} title="Delete this run (and its folder)" style={iconBtn(C.red)}><Trash2 size={12} /></button>
              )}
            </td>
          </tr>
          {open && hasDetail && (
            <tr style={{ background: '#fafbfc' }}>
              <td colSpan={10} style={{ padding: '8px 12px', borderTop: `1px solid ${C.cardBorder}` }}>
                {errs.length > 0 && (
                  <div style={{ marginBottom: notes.length ? 8 : 0 }}>
                    <div style={{ fontSize: 11, fontWeight: 700, color: C.red, marginBottom: 4 }}>Errors ({errs.length})</div>
                    {errs.map((e, i) => (
                      <div key={i} style={{ fontSize: 11, color: C.red, fontFamily: 'monospace', padding: '3px 8px', background: C.redBg, borderRadius: 4, marginBottom: 3, whiteSpace: 'pre-wrap', wordBreak: 'break-word' }}>
                        {(e.step != null ? `step ${e.step} ` : '') + (e.name || e.target || '') + (e.name || e.target ? ' — ' : '') + (e.error || JSON.stringify(e))}
                      </div>
                    ))}
                  </div>
                )}
                {notes.length > 0 && (
                  <div>
                    <div style={{ fontSize: 11, fontWeight: 700, color: C.textSub, marginBottom: 4 }}>Outputs / delivery</div>
                    {notes.map((f, i) => (
                      <div key={i} style={{ fontSize: 11, color: C.textSub, marginBottom: 2 }}>
                        {f.target ? `↑ ${f.target}: ${(f.rows ?? 0).toLocaleString()} rows${f.note ? ' — ' + f.note : ''}`
                          : f.email ? `✉ email: ${f.email.sent ? 'sent' : (f.email.error || 'not sent')}`
                          : f.delivery ? `➤ ${f.delivery.channel || 'delivery'}: ${f.delivery.sent ? 'sent' : (f.delivery.error || 'not sent')}`
                          : (f.note || JSON.stringify(f))}
                      </div>
                    ))}
                  </div>
                )}
              </td>
            </tr>
          )}
          </Fragment>
        )})}
      </tbody>
    </table>
    </>
  )
}

function ReportForm({ form, setForm, codeSteps, events, procs, newProc, setNewProc, sfDefaults = { database: '', schema: '', warehouse: '' }, addProc, addCode, addQuery, removeStep, onSave, onCancel }) {
  const set = (k, v) => setForm(f => ({ ...f, [k]: v }))
  const setSched = (k, v) => setForm(f => ({ ...f, schedule_config: { ...f.schedule_config, [k]: v } }))
  const setSplit = (k, v) => setForm(f => ({ ...f, split_config: { ...f.split_config, [k]: v } }))
  const setEmail = (k, v) => setForm(f => ({ ...f, email_config: { ...f.email_config, [k]: v } }))
  const setWa = (k, v) => setForm(f => ({ ...f, whatsapp_config: { ...f.whatsapp_config, [k]: v } }))
  const setSms = (k, v) => setForm(f => ({ ...f, sms_config: { ...f.sms_config, [k]: v } }))
  const setSqlT = (k, v) => setForm(f => ({ ...f, sqltable_config: { ...f.sqltable_config, [k]: v } }))
  const setSnow = (k, v) => setForm(f => ({ ...f, snowflake_config: { ...f.snowflake_config, [k]: v } }))
  const parseAddrs = (s) => s.split(/[,;]/).map(x => x.trim()).filter(Boolean)
  const sc = form.schedule_config || {}
  const sp = form.split_config || {}
  const em = form.email_config || {}
  const sf = form.snowflake_config || {}
  const sfTargets = sf.targets || []
  const setTarget = (i, k, v) => setSnow('targets', sfTargets.map((t, idx) => idx === i ? { ...t, [k]: v } : t))
  const addTarget = () => setSnow('targets', [...sfTargets, { source_file: '', table: '', mode: 'append', key_cols: [], watermark_col: '' }])
  const removeTarget = (i) => setSnow('targets', sfTargets.filter((_, idx) => idx !== i))
  const presetBtn = { background: 'none', border: 'none', padding: 0, cursor: 'pointer', fontSize: 10, color: C.primary, textDecoration: 'underline', fontWeight: 600 }
  // Deliver-to derives from output_type (folder/snowflake) + email enabled.
  const dFolder = form.output_type === 'folder' || form.output_type === 'both'
  const dSnow = form.output_type === 'snowflake' || form.output_type === 'both'
  const dEmail = !!em.enabled
  const wa = form.whatsapp_config || {}
  const sms = form.sms_config || {}
  const dWa = !!wa.enabled
  const dSms = !!sms.enabled
  const sqlt = form.sqltable_config || {}
  const dSqlT = !!sqlt.enabled
  // Folder / Snowflake / SQL Table are MUTUALLY EXCLUSIVE — at most ONE primary
  // destination. Clicking the active chip clears it, leaving none (valid: the
  // report can deliver by email/WhatsApp/SMS alone). 'email' is the existing
  // sentinel for "no file destination". Those three stay independent channels.
  // output_type carries the destination: folder | snowflake | both | sqltable |
  // none. 'email' stays valid for legacy email-only reports, but is NOT reused as
  // a stand-in for "no destination" — the API validates it as real email delivery
  // and rejects the save without recipients.
  const curDest = sqlt.enabled ? 'sqltable'
    : form.output_type === 'snowflake' ? 'snowflake'
      : (form.output_type === 'folder' || form.output_type === 'both') ? 'folder'
        : form.output_type === 'email' ? 'email' : 'none'
  const pickDest = (dest) => setForm(f => {
    const next = curDest === dest ? 'none' : dest
    return {
      ...f,
      output_type: next,
      sqltable_config: { ...f.sqltable_config, enabled: next === 'sqltable', skip_files: true },
    }
  })
  const [showQuery, setShowQuery] = useState(false)
  const [qName, setQName] = useState('')
  const [qSql, setQSql] = useState('')
  const [procLabel, setProcLabel] = useState('')
  const [editIdx, setEditIdx] = useState(null)   // step index being edited (query)
  const editQuery = (i) => {
    const s = form.steps[i]
    setQName(s.name || '')
    setQSql(s.params?.sql || '')
    setEditIdx(i)
    setShowQuery(true)
  }
  const cancelQuery = () => { setShowQuery(false); setQName(''); setQSql(''); setEditIdx(null) }

  // Proc-step params editor (variables passed to the stored procedure).
  const [procEditIdx, setProcEditIdx] = useState(null)
  const [procParams, setProcParams] = useState([])   // [{name, value}]
  const [procOutName, setProcOutName] = useState('')
  const [procLoading, setProcLoading] = useState(false)
  const editProc = (i) => {
    const s = form.steps[i]
    const p = s.params || {}
    setProcEditIdx(i)
    setProcOutName(s.label || '')
    setProcParams(Object.keys(p).map(k => ({ name: k, value: String(p[k] ?? '') })))
  }
  const loadProcParams = async () => {
    const s = form.steps[procEditIdx]
    if (!s) return
    setProcLoading(true)
    try {
      const { data } = await reportGenAPI.procParams(s.name)
      const declared = (data?.data || [])
      // keep any values the user already typed, add any missing declared params
      setProcParams(prev => {
        const byName = Object.fromEntries(prev.map(r => [r.name, r.value]))
        return declared.map(d => ({ name: d.name, value: byName[d.name] ?? '', type: d.type, allowed: d.allowed }))
      })
      if (!declared.length) toast('This procedure has no input parameters')
    } catch { toast.error('Could not load procedure parameters') }
    finally { setProcLoading(false) }
  }
  const setProcParam = (i, k, v) => setProcParams(ps => ps.map((r, idx) => idx === i ? { ...r, [k]: v } : r))
  const addProcParam = () => setProcParams(ps => [...ps, { name: '', value: '' }])
  const removeProcParam = (i) => setProcParams(ps => ps.filter((_, idx) => idx !== i))
  const saveProc = () => {
    const params = {}
    for (const r of procParams) {
      const n = String(r.name || '').trim()
      if (!n) continue
      // A blank value is passed to the procedure as NULL (not an empty string),
      // so leaving a filter param empty means "no filter / all".
      const v = r.value
      params[n] = (v === '' || v == null) ? null : v
    }
    setForm(f => ({ ...f, steps: f.steps.map((st, idx) => {
      if (idx !== procEditIdx) return st
      const next = { ...st, params }
      if (procOutName.trim()) next.label = procOutName.trim(); else delete next.label
      return next
    }) }))
    setProcEditIdx(null); setProcParams([]); setProcOutName('')
  }
  const cancelProc = () => { setProcEditIdx(null); setProcParams([]); setProcOutName('') }
  // Drag-and-drop reorder for "Steps (run in order)": move item from -> to.
  const [dragIdx, setDragIdx] = useState(null)
  const [overIdx, setOverIdx] = useState(null)
  const moveStepTo = (from, to) => setForm(f => {
    if (from == null || to == null || from === to) return f
    const steps = [...f.steps]
    const [moved] = steps.splice(from, 1)
    steps.splice(to, 0, moved)
    return { ...f, steps }
  })
  // Toggle a value in a comma-list param (multi-select); appends in click order.
  const toggleParamValue = (i, val) => setProcParams(ps => ps.map((r, idx) => {
    if (idx !== i) return r
    const list = String(r.value || '').split(',').map(x => x.trim()).filter(Boolean)
    const at = list.indexOf(val)
    if (at >= 0) list.splice(at, 1); else list.push(val)
    return { ...r, value: list.join(',') }
  }))
  const stepBadge = (t) => t === 'sql' ? { bg: C.primaryLight, fg: C.primary }
    : t === 'query' ? { bg: '#dcfce7', fg: '#166534' }
    : { bg: '#fef3c7', fg: '#92400e' }
  const submitQuery = () => {
    if (!qName.trim() || !qSql.trim()) { toast.error('Give the query a name and SQL'); return }
    if (editIdx != null) {
      // Update the existing query step in place.
      setForm(f => ({ ...f, steps: f.steps.map((st, idx) =>
        idx === editIdx ? { type: 'query', name: qName.trim(), params: { sql: qSql.trim() } } : st) }))
    } else {
      addQuery(qName, qSql)
    }
    setQName(''); setQSql(''); setShowQuery(false); setEditIdx(null)
  }
  return (
    // Rendered inside <Modal> — the popup supplies the card chrome and title.
    <div style={{ padding: 20 }}>
      <div style={{ marginBottom: 14 }}>
        <Field label="Name"><input value={form.name} onChange={e => set('name', e.target.value)} style={inp} /></Field>
      </div>

      {/* Steps */}
      <label style={lbl}>Steps (run in order)</label>
      <div style={{ border: `1px solid ${C.cardBorder}`, borderRadius: 8, overflow: 'hidden', marginBottom: 10 }}>
        {form.steps.length === 0 && <div style={{ padding: 12, color: C.textMuted, fontSize: 12 }}>No steps yet.</div>}
        {form.steps.map((s, i) => (
          <div key={i}
               draggable
               onDragStart={() => setDragIdx(i)}
               onDragOver={e => { e.preventDefault(); if (overIdx !== i) setOverIdx(i) }}
               onDrop={() => { moveStepTo(dragIdx, i); setDragIdx(null); setOverIdx(null) }}
               onDragEnd={() => { setDragIdx(null); setOverIdx(null) }}
               style={{ display: 'flex', alignItems: 'center', gap: 10, padding: '8px 12px',
                        borderBottom: i < form.steps.length - 1 ? `1px solid ${C.cardBorder}` : 'none',
                        background: overIdx === i && dragIdx !== null && dragIdx !== i ? C.primaryLight : (dragIdx === i ? '#f1f5f9' : 'transparent'),
                        borderTop: overIdx === i && dragIdx !== null && dragIdx !== i ? `2px solid ${C.primary}` : '2px solid transparent',
                        opacity: dragIdx === i ? 0.5 : 1 }}>
            <span title="Drag to reorder" style={{ cursor: 'grab', color: C.textMuted, display: 'inline-flex' }}><GripVertical size={14} /></span>
            <span style={{ fontSize: 10, fontWeight: 700, padding: '2px 8px', borderRadius: 4,
                           background: stepBadge(s.type).bg, color: stepBadge(s.type).fg }}>{s.type.toUpperCase()}</span>
            <span style={{ fontFamily: 'monospace', fontSize: 12 }}>{s.name}</span>
            {s.label && (
              <span title="output file name" style={{ fontSize: 11, color: C.textSub, display: 'inline-flex', alignItems: 'center', gap: 4 }}>
                → <span style={{ fontFamily: 'monospace' }}>{s.label}</span>
              </span>
            )}
            {s.type === 'query' && (
              <span title={s.params?.sql} style={{ fontFamily: 'monospace', fontSize: 11, color: C.textMuted, maxWidth: 260, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                {s.params?.sql}
              </span>
            )}
            {s.type === 'sql' && s.params && Object.keys(s.params).length > 0 && (
              <span title="parameters" style={{ fontFamily: 'monospace', fontSize: 11, color: C.textMuted }}>
                ({Object.entries(s.params).map(([k, v]) => `@${k}=${v == null || v === '' ? 'NULL' : v}`).join(', ')})
              </span>
            )}
            <div style={{ display: 'flex', gap: 4, marginLeft: 'auto' }}>
              {s.type === 'query' && (
                <button onClick={() => editQuery(i)} title="Edit query" style={iconBtn(C.textSub)}><Pencil size={13} /></button>
              )}
              {s.type === 'sql' && (
                <button onClick={() => editProc(i)} title="Edit parameters / output name" style={iconBtn(C.textSub)}><Pencil size={13} /></button>
              )}
              <button onClick={() => removeStep(i)} title="Remove step" style={iconBtn(C.textMuted)}><X size={13} /></button>
            </div>
          </div>
        ))}
      </div>
      <div style={{ display: 'flex', gap: 8, marginBottom: 16, flexWrap: 'wrap' }}>
        <input value={newProc} onChange={e => setNewProc(e.target.value)} placeholder="pick or type a stored procedure"
               list="proc-list" onKeyDown={e => e.key === 'Enter' && (addProc(procLabel), setProcLabel(''))}
               style={{ ...inp, width: 240, fontFamily: 'monospace', fontSize: 12 }} />
        <datalist id="proc-list">
          {(procs || []).map(p => <option key={p.full} value={p.full}>{p.schema}</option>)}
        </datalist>
        <input value={procLabel} onChange={e => setProcLabel(e.target.value)} placeholder="output name (optional)"
               title="Custom file name for this procedure's output (defaults to the proc name)"
               style={{ ...inp, width: 180, fontSize: 12 }} />
        <button onClick={() => { addProc(procLabel); setProcLabel('') }} style={btn()}><Plus size={12} /> Add procedure</button>
        {codeSteps.length > 0 && (
          <select onChange={e => { addCode(e.target.value); e.target.value = '' }} defaultValue="" style={{ ...inp, width: 220 }}>
            <option value="" disabled>+ Add code step…</option>
            {codeSteps.map(cs => <option key={cs.name} value={cs.name}>{cs.name}</option>)}
          </select>
        )}
        <button onClick={() => showQuery ? cancelQuery() : (setEditIdx(null), setQName(''), setQSql(''), setShowQuery(true))} style={btn()}><Plus size={12} /> Add SQL query</button>
      </div>

      {/* SQL query editor — paste a read-only SELECT to export as its own file */}
      {showQuery && (
        <div style={{ border: `1px solid ${C.cardBorder}`, borderRadius: 8, padding: 12, marginBottom: 16, background: '#f8fafc' }}>
          <div style={{ fontSize: 12, fontWeight: 700, color: C.textSub, marginBottom: 8 }}>
            {editIdx != null ? 'Edit SQL query' : 'New SQL query'}
          </div>
          <div style={{ display: 'flex', gap: 8, marginBottom: 8, alignItems: 'center' }}>
            <label style={{ ...lbl, margin: 0, minWidth: 90 }}>Output name</label>
            <input value={qName} onChange={e => setQName(e.target.value)} placeholder="e.g. daily_sales"
                   style={{ ...inp, width: 240, fontFamily: 'monospace', fontSize: 12 }} />
            <span style={{ fontSize: 11, color: C.textMuted }}>→ saved as &lt;name&gt;.{form.file_format}</span>
          </div>
          <textarea value={qSql} onChange={e => setQSql(e.target.value)} rows={8}
                    placeholder="SELECT ... FROM ...   (read-only; EXEC allowed only for sp_executesql)"
                    style={{ ...inp, width: '100%', fontFamily: 'monospace', fontSize: 12, resize: 'vertical' }} />
          <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8, marginTop: 8 }}>
            <button onClick={cancelQuery} style={btn()}>Cancel</button>
            <button onClick={submitQuery} style={btn(C.primary, '#fff')}>
              {editIdx != null ? <><Pencil size={12} /> Update query step</> : <><Plus size={12} /> Add query step</>}
            </button>
          </div>
        </div>
      )}

      {/* Stored-procedure params editor */}
      {procEditIdx != null && form.steps[procEditIdx] && (
        <div style={{ border: `1px solid ${C.cardBorder}`, borderRadius: 8, padding: 12, marginBottom: 16, background: '#f8fafc' }}>
          <div style={{ fontSize: 12, fontWeight: 700, color: C.textSub, marginBottom: 8 }}>
            Procedure: <span style={{ fontFamily: 'monospace' }}>{form.steps[procEditIdx].name}</span>
          </div>
          <div style={{ display: 'flex', gap: 8, marginBottom: 10, alignItems: 'center' }}>
            <label style={{ ...lbl, margin: 0, minWidth: 90 }}>Output name</label>
            <input value={procOutName} onChange={e => setProcOutName(e.target.value)} placeholder="(defaults to proc name)"
                   style={{ ...inp, width: 240, fontFamily: 'monospace', fontSize: 12 }} />
          </div>
          <div style={{ display: 'flex', alignItems: 'center', gap: 10, marginBottom: 4 }}>
            <label style={{ ...lbl, margin: 0 }}>Parameters (variables)</label>
            <button onClick={loadProcParams} disabled={procLoading} style={btn()}>
              <RefreshCw size={12} className={procLoading ? 'spin' : ''} /> Load from procedure
            </button>
          </div>
          <div style={{ fontSize: 10, color: C.textMuted, marginBottom: 8 }}>
            Leave a value blank to pass <b>NULL</b> — fill only the parameters you want, the rest go as NULL.
          </div>
          {procParams.length === 0 && (
            <div style={{ fontSize: 11, color: C.textMuted, marginBottom: 8 }}>
              No parameters. Click “Load from procedure” to pull its @variables, or add them manually.
            </div>
          )}
          {procParams.map((p, i) => (
            <div key={i} style={{ display: 'flex', gap: 8, marginBottom: 6, alignItems: 'center' }}>
              <span style={{ fontFamily: 'monospace', fontSize: 12, color: C.textSub }}>@</span>
              <input value={p.name} onChange={e => setProcParam(i, 'name', e.target.value)} placeholder="param name"
                     style={{ ...inp, width: 200, fontFamily: 'monospace', fontSize: 12 }} />
              <span style={{ color: C.textMuted }}>=</span>
              {p.allowed?.length ? (
                <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
                  <input value={p.value} onChange={e => setProcParam(i, 'value', e.target.value)}
                         placeholder="blank = NULL — click labels below (order = run order), or type"
                         style={{ ...inp, width: 340, fontSize: 12 }} />
                  <div style={{ display: 'flex', flexWrap: 'wrap', gap: 4 }}>
                    {p.allowed.map(o => {
                      const list = String(p.value || '').split(',').map(x => x.trim()).filter(Boolean)
                      const pos = list.indexOf(o.value)
                      const on = pos >= 0
                      return (
                        <button key={o.value} type="button" onClick={() => toggleParamValue(i, o.value)}
                          title={o.label}
                          style={{ display: 'inline-flex', alignItems: 'center', gap: 4, fontSize: 11,
                                   padding: '2px 8px', borderRadius: 20, cursor: 'pointer',
                                   border: `1px solid ${on ? C.primary : C.cardBorder}`,
                                   background: on ? C.primary : '#fff', color: on ? '#fff' : C.textSub }}>
                          {on && <span style={{ fontWeight: 700 }}>{pos + 1}</span>}{o.value}
                        </button>
                      )
                    })}
                  </div>
                </div>
              ) : (
                <input value={p.value} onChange={e => setProcParam(i, 'value', e.target.value)} placeholder="blank = NULL"
                       style={{ ...inp, width: 220, fontSize: 12 }} />
              )}
              {p.type && <span style={{ fontSize: 10, color: C.textMuted, alignSelf: 'flex-start' }}>{p.type}</span>}
              <button onClick={() => removeProcParam(i)} style={iconBtn(C.textMuted)}><X size={13} /></button>
            </div>
          ))}
          <div style={{ display: 'flex', justifyContent: 'space-between', marginTop: 8 }}>
            <button onClick={addProcParam} style={btn()}><Plus size={12} /> Add parameter</button>
            <div style={{ display: 'flex', gap: 8 }}>
              <button onClick={cancelProc} style={btn()}>Cancel</button>
              <button onClick={saveProc} style={btn(C.primary, '#fff')}><Pencil size={12} /> Save parameters</button>
            </div>
          </div>
        </div>
      )}

      {/* Destination — exactly ONE of Folder / Snowflake / SQL Table.
          Email / WhatsApp / SMS are separate notification channels. */}
      <label style={lbl}>Deliver to</label>
      <div style={{ fontSize: 11, color: C.textMuted, marginBottom: 6 }}>
        Pick at most one destination — click it again to clear. Email, WhatsApp and SMS
        can be added on top, and work on their own if no destination is chosen.
      </div>
      <div style={{ display: 'flex', gap: 10, marginBottom: 6, flexWrap: 'wrap' }}>
        <DeliverChip active={curDest === 'folder'} icon={<FolderOutput size={14} />} label="Folder"
          onClick={() => pickDest('folder')} />
        <DeliverChip active={curDest === 'snowflake'} icon={<Database size={14} />} label="Snowflake"
          onClick={() => pickDest('snowflake')} />
        <DeliverChip active={curDest === 'sqltable'} icon={<Table2 size={14} />} label="SQL Table"
          onClick={() => pickDest('sqltable')} />
        <DeliverChip active={dEmail} icon={<Mail size={14} />} label="Email"
          onClick={() => setEmail('enabled', !dEmail)} />
        <DeliverChip active={dWa} icon={<MessageCircle size={14} />} label="WhatsApp"
          onClick={() => setWa('enabled', !dWa)} />
        <DeliverChip active={dSms} icon={<MessageSquare size={14} />} label="SMS"
          onClick={() => setSms('enabled', !dSms)} />
      </div>

      {/* SQL-table destination — the result set goes ONLY here, no files */}
      {dSqlT && (
        <div style={{ border: `1px solid ${C.cardBorder}`, borderRadius: 8, padding: 12,
                      marginBottom: 14, background: '#f8fafc' }}>
          <div style={{ fontSize: 11, color: C.textMuted, marginBottom: 10 }}>
            Each step is appended to its own table, one table per step, named
            <b> prefix + step output name</b>. Every row is stamped with <code>SESSION_ID</code> and
            <code> RUN_AT</code>. The table is created on the first run and new columns are added
            automatically, so reports whose columns vary by run keep working.
            <b> No files are written</b> — that is the point of this destination.
          </div>
          <div style={{ display: 'flex', gap: 10, flexWrap: 'wrap' }}>
            <Field label="Schema">
              <input value={sqlt.schema || ''} onChange={e => setSqlT('schema', e.target.value)}
                     placeholder="dbo" style={{ ...inp, width: 110 }} />
            </Field>
            <Field label="Table prefix">
              <input value={sqlt.table_prefix || ''} onChange={e => setSqlT('table_prefix', e.target.value)}
                     placeholder="ARS_RPT_" style={{ ...inp, width: 170, fontFamily: 'monospace' }} />
            </Field>
            <Field label="Mode">
              <select value={sqlt.mode || 'append'} onChange={e => setSqlT('mode', e.target.value)}
                      style={{ ...inp, width: 230 }}>
                <option value="append">Append — keep history per run</option>
                <option value="replace">Replace — latest run only</option>
              </select>
            </Field>
            {(sqlt.mode || 'append') === 'append' && (
              <Field label="Keep days (0 = forever)">
                <input type="number" min="0" value={sqlt.retention_days ?? 5}
                       onChange={e => setSqlT('retention_days', Number(e.target.value))}
                       style={{ ...inp, width: 140 }} />
              </Field>
            )}
          </div>
          <div style={{ fontSize: 11, color: C.textMuted, marginTop: 8 }}>
            {(sqlt.mode || 'append') === 'append'
              ? 'Rows accumulate across runs. After each append, rows older than the keep-days window are deleted so the table does not grow without bound. Set 0 to keep everything.'
              : 'The table is emptied at the start of each run and holds only that run’s rows, so keep-days does not apply.'}
          </div>
        </div>
      )}
      {!dFolder && !dSnow && dEmail && (
        <div style={{ fontSize: 11, color: C.textMuted, marginBottom: 12 }}>
          Email only — files are generated just to build the attachment, not kept.
        </div>
      )}
      {curDest === 'none' && !dEmail && !dWa && !dSms && (
        <div style={{ fontSize: 11, color: C.amber, marginBottom: 12 }}>
          Nothing to deliver to — pick a destination, or enable Email / WhatsApp / SMS.
        </div>
      )}
      <div style={{ height: 8 }} />

      {/* Folder */}
      {dFolder && (
        <div style={{ marginBottom: 16 }}>
          <Field label="Export folder (optional — defaults to backend/exports)">
            <input value={form.base_dir} onChange={e => set('base_dir', e.target.value)}
                   placeholder="D:\exports" style={{ ...inp, fontFamily: 'monospace' }} />
          </Field>
          <label style={{ display: 'flex', alignItems: 'center', gap: 8, fontSize: 12, color: C.textSub, cursor: 'pointer', marginTop: 8 }}>
            <input type="checkbox" checked={!!form.folder_per_run}
                   onChange={e => set('folder_per_run', e.target.checked)}
                   style={{ width: 14, height: 14, cursor: 'pointer' }} />
            Create a new sub-folder for each run
          </label>
          <div style={{ fontSize: 11, color: C.textMuted, marginTop: 4 }}>
            {form.folder_per_run
              ? <>Files go to &lt;folder&gt;\data\&lt;YYYYMMDD&gt;\&lt;session_code&gt;\ — a fresh folder each run, grouped by date.</>
              : <>Files go to &lt;folder&gt;\data\&lt;YYYYMMDD&gt;\ — one folder per day, reused (overwrites same-named files).</>}
          </div>
        </div>
      )}

      {dSnow && (
        <div style={{ marginBottom: 16 }}>
          <label style={lbl}>Snowflake sync</label>
          <div style={{ border: `1px solid ${C.cardBorder}`, borderRadius: 8, padding: 12, background: '#f8fafc' }}>
            <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr 1fr', gap: 12, marginBottom: 4 }}>
              <div>
                <label style={lbl}>Database</label>
                <input value={sf.database || ''} onChange={e => setSnow('database', e.target.value)}
                       placeholder={sfDefaults.database ? `default: ${sfDefaults.database}` : 'ANALYTICS'} style={{ ...inp, fontSize: 12 }} />
              </div>
              <div>
                <label style={lbl}>Schema</label>
                <input value={sf.schema || ''} onChange={e => setSnow('schema', e.target.value)}
                       placeholder={sfDefaults.schema ? `default: ${sfDefaults.schema}` : 'MIS_REPORTS'} style={{ ...inp, fontSize: 12 }} />
              </div>
              <div>
                <label style={lbl}>Warehouse (optional)</label>
                <input value={sf.warehouse || ''} onChange={e => setSnow('warehouse', e.target.value)}
                       placeholder={sfDefaults.warehouse ? `default: ${sfDefaults.warehouse}` : 'uses default'} style={{ ...inp, fontSize: 12 }} />
              </div>
            </div>
            {form.output_type === 'snowflake' && (
              <>
                <label style={{ display: 'flex', alignItems: 'center', gap: 8, cursor: 'pointer', fontSize: 12, marginBottom: 6 }}>
                  <input type="checkbox" checked={sf.cleanup_after_upload !== false} onChange={e => setSnow('cleanup_after_upload', e.target.checked)}
                         style={{ width: 14, height: 14, cursor: 'pointer' }} />
                  <span><b>Delete local files after upload</b> — remove this run's CSVs once they're in Snowflake (kept if the upload fails)</span>
                </label>
                <label style={{ display: 'flex', alignItems: 'center', gap: 8, cursor: 'pointer', fontSize: 12, marginBottom: 8 }}>
                  <input type="checkbox" checked={sf.direct === true} onChange={e => setSnow('direct', e.target.checked)}
                         style={{ width: 14, height: 14, cursor: 'pointer' }} />
                  <span><b>Direct load</b> (no CSV) — stream straight to Snowflake. Slower than CSV+upload; leave off unless you need zero disk writes.</span>
                </label>
              </>
            )}
            {form.output_type === 'both' && (
              <div style={{ fontSize: 10, color: C.textMuted, marginBottom: 8 }}>
                Output is <b>both</b> → files are written for the folder and reused for Snowflake; local files are kept.
              </div>
            )}
            <div style={{ fontSize: 10, color: C.textMuted, marginBottom: 10, display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
              <span>Blank fields use the Settings → Snowflake connection{sfDefaults.database ? ` (${sfDefaults.database}.${sfDefaults.schema || '—'}${sfDefaults.warehouse ? ' / ' + sfDefaults.warehouse : ''})` : ''}.</span>
              {(sf.schema || sfDefaults.schema || '').toUpperCase() === 'BRONZE' && (
                <span style={{ color: C.red, fontWeight: 600 }}>
                  ⚠ {(sf.schema || sfDefaults.schema).toUpperCase()} is the SAP data lake — set a reporting schema (e.g. MIS_REPORTS) or its tables get swept.
                </span>
              )}
              {!sf.schema && !sfDefaults.schema && (
                <button type="button" onClick={() => { setSnow('database', sfDefaults.database || sf.database); setSnow('schema', 'MIS_REPORTS'); if (sfDefaults.warehouse) setSnow('warehouse', sfDefaults.warehouse) }}
                        style={{ ...btn(), fontSize: 10 }}>Use MIS_REPORTS</button>
              )}
            </div>
            <label style={lbl}>Targets — one per file → Snowflake table</label>
            {sfTargets.length === 0 && (
              <div style={{ fontSize: 11, color: C.textMuted, margin: '2px 0 8px' }}>No targets yet.</div>
            )}
            {sfTargets.map((t, i) => {
              const upsert = (t.mode || 'append') === 'upsert'
              return (
              <div key={i} style={{ display: 'grid', gridTemplateColumns: upsert ? '1fr 1fr 0.8fr 1.2fr 1fr auto' : '1fr 1fr 0.8fr auto', gap: 8, marginBottom: 8, alignItems: 'center' }}>
                <input value={t.source_file || ''} onChange={e => setTarget(i, 'source_file', e.target.value)}
                       placeholder="source file/proc" title="Which step's output (proc or query name)"
                       style={{ ...inp, fontSize: 11, fontFamily: 'monospace' }} />
                <input value={t.table || ''} onChange={e => setTarget(i, 'table', e.target.value)}
                       placeholder="target table" style={{ ...inp, fontSize: 11, fontFamily: 'monospace' }} />
                <select value={t.mode || 'append'} onChange={e => setTarget(i, 'mode', e.target.value)}
                        title="append = INSERT rows; upsert = MERGE on key cols"
                        style={{ ...inp, fontSize: 11 }}>
                  <option value="append">append</option>
                  <option value="upsert">upsert</option>
                </select>
                {upsert && (
                  <input value={(t.key_cols || []).join(', ')} onChange={e => setTarget(i, 'key_cols', e.target.value.split(',').map(c => c.trim()).filter(Boolean))}
                         placeholder="key cols (merge on)" style={{ ...inp, fontSize: 11, fontFamily: 'monospace' }} />
                )}
                {upsert && (
                  <input value={t.watermark_col || ''} onChange={e => setTarget(i, 'watermark_col', e.target.value)}
                         placeholder="watermark col (opt)" title="Only rows newer than last sync"
                         style={{ ...inp, fontSize: 11, fontFamily: 'monospace' }} />
                )}
                <button onClick={() => removeTarget(i)} style={iconBtn(C.textMuted)}><X size={13} /></button>
              </div>
            )})}
            <button onClick={addTarget} style={btn()}><Plus size={12} /> Add target</button>
            <div style={{ fontSize: 10, color: C.textMuted, marginTop: 8 }}>
              <b>append</b> = insert the file's rows each run (stamped with _SESSION_CODE / _LOADED_AT).
              <b> upsert</b> = merge on key cols (+ optional watermark for incremental). The target table
              is auto-created if missing; DB/schema/warehouse fall back to Settings → Snowflake.
            </div>
          </div>
        </div>
      )}

      {/* Split output — applies to folder files AND emailed attachments */}
      {(dFolder || dEmail) && (
        <div style={{ marginBottom: 16 }}>
          <label style={{ ...lbl, display: 'flex', alignItems: 'center', gap: 8, cursor: 'pointer' }}>
            <input type="checkbox" checked={!!sp.enabled}
                   onChange={e => setSplit('enabled', e.target.checked)}
                   style={{ width: 14, height: 14, cursor: 'pointer' }} />
            Split output into multiple files{dEmail && !dFolder ? ' (splits the email attachments)' : ''}
          </label>
          {sp.enabled && (
            <div style={{ border: `1px solid ${C.cardBorder}`, borderRadius: 8, padding: 12, marginTop: 6, background: '#f8fafc' }}>
              <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 12, marginBottom: 10 }}>
                <div>
                  <label style={lbl}>Split by</label>
                  <select value={sp.method} onChange={e => setSplit('method', e.target.value)} style={{ ...inp, fontSize: 12 }}>
                    <option value="product">Product hierarchy</option>
                    <option value="store">Store hierarchy</option>
                    <option value="none">Size only</option>
                  </select>
                </div>
                <div>
                  <label style={lbl}>Max rows per file</label>
                  <input type="number" min="1" value={sp.max_rows}
                         onChange={e => setSplit('max_rows', +e.target.value)}
                         style={{ ...inp, fontSize: 12 }} />
                </div>
              </div>
              {sp.method === 'product' && (
                <div>
                  <label style={lbl}>Product hierarchy columns</label>
                  <input value={(sp.product_hierarchy || []).join(', ')}
                         onChange={e => setSplit('product_hierarchy', e.target.value.split(',').map(c => c.trim()).filter(Boolean))}
                         placeholder="SEG, DIV, SUB_DIV, MAJ_CAT"
                         style={{ ...inp, fontSize: 12, fontFamily: 'monospace' }} />
                </div>
              )}
              {sp.method === 'store' && (
                <div>
                  <label style={lbl}>Store hierarchy columns</label>
                  <input value={(sp.store_hierarchy || []).join(', ')}
                         onChange={e => setSplit('store_hierarchy', e.target.value.split(',').map(c => c.trim()).filter(Boolean))}
                         placeholder="ZONE, REG, STORE"
                         style={{ ...inp, fontSize: 12, fontFamily: 'monospace' }} />
                </div>
              )}
              <div style={{ fontSize: 10, color: C.textMuted, marginTop: 6 }}>
                {sp.method === 'none'
                  ? 'One file, split into parts when it exceeds max rows.'
                  : 'One file per group of the chosen columns; a group over max rows is split into _part2, _part3…'}
                {' '}Columns not present in a result set are ignored.
              </div>
            </div>
          )}
        </div>
      )}

      {/* Email delivery (shown when the Email chip above is on) */}
      {dEmail && (
        <div style={{ marginBottom: 16 }}>
          <label style={lbl}>Email settings</label>
          <div style={{ border: `1px solid ${C.cardBorder}`, borderRadius: 8, padding: 12, marginTop: 6, background: '#f8fafc' }}>
            <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 12, marginBottom: 10 }}>
              <div>
                <label style={lbl}>Attach as</label>
                <select value={em.attach_format} onChange={e => setEmail('attach_format', e.target.value)} style={{ ...inp, fontSize: 12 }}>
                  <option value="xlsx">Excel (.xlsx)</option>
                  <option value="pdf">PDF (.pdf)</option>
                  <option value="docx">Word (.docx)</option>
                  <option value="source">Original files (as generated)</option>
                </select>
              </div>
              <div>
                <label style={lbl}>Send</label>
                <select value={em.attach_scope || 'all'} onChange={e => setEmail('attach_scope', e.target.value)} style={{ ...inp, fontSize: 12 }}>
                  <option value="all">All files</option>
                  <option value="manifest">Manifest only</option>
                </select>
              </div>
            </div>
            {em.attach_scope === 'manifest' && (
              <div style={{ fontSize: 10, color: C.textMuted, margin: '-4px 0 10px' }}>
                Add the <code style={{ fontFamily: 'monospace' }}>build_manifest</code> code step so a manifest exists to email.
              </div>
            )}
            <div style={{ marginBottom: 10, display: 'flex', flexDirection: 'column', gap: 8 }}>
              <label style={{ display: 'flex', alignItems: 'center', gap: 8, fontSize: 12, color: C.textSub, cursor: 'pointer' }}>
                <input type="checkbox" checked={!!em.zip} onChange={e => setEmail('zip', e.target.checked)}
                       style={{ width: 14, height: 14, cursor: 'pointer' }} />
                Zip attachments into one file
              </label>
              <label style={{ display: 'flex', alignItems: 'center', gap: 8, fontSize: 12, color: C.textSub, cursor: 'pointer' }}>
                <input type="checkbox" checked={!!em.notify_on_fail} onChange={e => setEmail('notify_on_fail', e.target.checked)}
                       style={{ width: 14, height: 14, cursor: 'pointer' }} />
                Also email these recipients if the report fails
              </label>
            </div>
            <div style={{ marginBottom: 10 }}>
              <label style={lbl}>To</label>
              <input value={(em.to || []).join(', ')} onChange={e => setEmail('to', parseAddrs(e.target.value))}
                     placeholder="alice@company.com, bob@company.com" style={{ ...inp, fontSize: 12 }} />
            </div>
            <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 12, marginBottom: 10 }}>
              <div>
                <label style={lbl}>Cc</label>
                <input value={(em.cc || []).join(', ')} onChange={e => setEmail('cc', parseAddrs(e.target.value))}
                       placeholder="optional" style={{ ...inp, fontSize: 12 }} />
              </div>
              <div>
                <label style={lbl}>Bcc</label>
                <input value={(em.bcc || []).join(', ')} onChange={e => setEmail('bcc', parseAddrs(e.target.value))}
                       placeholder="optional" style={{ ...inp, fontSize: 12 }} />
              </div>
            </div>
            <div style={{ marginBottom: 10 }}>
              <label style={lbl}>Subject</label>
              <input value={em.subject || ''} onChange={e => setEmail('subject', e.target.value)}
                     placeholder="Report: {name}" style={{ ...inp, fontSize: 12 }} />
            </div>
            <div>
              <label style={lbl}>Message</label>
              <textarea value={em.body || ''} onChange={e => setEmail('body', e.target.value)} rows={3}
                        placeholder="Optional email body" style={{ ...inp, fontSize: 12, width: '100%', resize: 'vertical' }} />
            </div>
            <div style={{ fontSize: 10, color: C.textMuted, marginTop: 6 }}>
              Multiple addresses separated by comma. Requires SMTP to be configured on the server.
            </div>
          </div>
        </div>
      )}

      {/* WhatsApp settings */}
      {dWa && (
        <div style={{ marginBottom: 16 }}>
          <label style={lbl}>WhatsApp settings</label>
          <div style={{ border: `1px solid ${C.cardBorder}`, borderRadius: 8, padding: 12, marginTop: 6, background: '#f8fafc' }}>
            <div style={{ marginBottom: 10 }}>
              <label style={lbl}>To (numbers with country code, comma-separated)</label>
              <input value={(wa.to || []).join(', ')} onChange={e => setWa('to', parseAddrs(e.target.value))}
                     placeholder="+91 9800000001, +91 9800000002" style={{ ...inp, fontSize: 12, fontFamily: 'monospace' }} />
            </div>
            <div style={{ marginBottom: 10 }}>
              <label style={lbl}>Message</label>
              <input value={wa.message || ''} onChange={e => setWa('message', e.target.value)}
                     placeholder="Report {report} is ready — {rows} rows." style={{ ...inp, fontSize: 12 }} />
            </div>
            <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 12, marginBottom: 10, alignItems: 'end' }}>
              <label style={{ display: 'flex', alignItems: 'center', gap: 8, fontSize: 12, color: C.textSub, cursor: 'pointer' }}>
                <input type="checkbox" checked={!!wa.attach} onChange={e => setWa('attach', e.target.checked)} style={{ width: 14, height: 14, cursor: 'pointer' }} />
                Attach the report file (as a document)
              </label>
              {wa.attach && (
                <div>
                  <label style={lbl}>Attach as</label>
                  <select value={wa.attach_format || 'xlsx'} onChange={e => setWa('attach_format', e.target.value)} style={{ ...inp, fontSize: 12 }}>
                    <option value="xlsx">Excel (.xlsx)</option>
                    <option value="pdf">PDF (.pdf)</option>
                    <option value="source">Original files</option>
                  </select>
                </div>
              )}
            </div>
            <div>
              <label style={lbl}>Template name (for scheduled/business-initiated sends)</label>
              <input value={wa.template || ''} onChange={e => setWa('template', e.target.value)}
                     placeholder="ars_report_ready (blank = free-form, only within 24h window)" style={{ ...inp, fontSize: 12, fontFamily: 'monospace' }} />
            </div>
            <div style={{ fontSize: 10, color: C.textMuted, marginTop: 6 }}>
              Placeholders: {'{report} {status} {rows} {when}'}. Meta Cloud creds set in Settings → WhatsApp.
            </div>
          </div>
        </div>
      )}

      {/* SMS settings */}
      {dSms && (
        <div style={{ marginBottom: 16 }}>
          <label style={lbl}>SMS settings</label>
          <div style={{ border: `1px solid ${C.cardBorder}`, borderRadius: 8, padding: 12, marginTop: 6, background: '#f8fafc' }}>
            <div style={{ marginBottom: 10 }}>
              <label style={lbl}>To (numbers, comma-separated)</label>
              <input value={(sms.to || []).join(', ')} onChange={e => setSms('to', parseAddrs(e.target.value))}
                     placeholder="+91 9800000001" style={{ ...inp, fontSize: 12, fontFamily: 'monospace' }} />
            </div>
            <div>
              <label style={lbl}>Message (text only — no file)</label>
              <input value={sms.message || ''} onChange={e => setSms('message', e.target.value)}
                     placeholder="ARS {report}: {status}, {rows} rows on {when}" style={{ ...inp, fontSize: 12 }} />
            </div>
            <div style={{ fontSize: 10, color: C.textMuted, marginTop: 6 }}>
              Placeholders: {'{report} {status} {rows} {when}'}. Maps to your MSG91 DLT template variable. Creds/template in Settings → SMS.
            </div>
          </div>
        </div>
      )}

      {/* Trigger */}
      <label style={lbl}>When should it generate?</label>
      <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr 1fr', gap: 10, marginBottom: 16 }}>
        <TriggerCard active={form.trigger_type === 'schedule'} onClick={() => set('trigger_type', 'schedule')} icon={<Clock size={14} />} title="On a schedule">
          <select value={sc.freq} onChange={e => setSched('freq', e.target.value)} style={{ ...inp, fontSize: 12, marginBottom: 6 }}>
            <option value="once">One time (specific date)</option>
            <option value="daily">Daily</option>
            <option value="weekly">Weekly</option>
            <option value="monthly">Monthly</option>
            <option value="every_n_hours">Every N hours</option>
          </select>

          {sc.freq === 'once' && (
            <input type="datetime-local" value={sc.datetime || ''}
                   onChange={e => setSched('datetime', e.target.value)}
                   style={{ ...inp, fontSize: 12 }} />
          )}

          {sc.freq === 'every_n_hours' && (
            <>
              <div style={{ display: 'flex', alignItems: 'center', gap: 6, marginBottom: 6 }}>
                <span style={{ fontSize: 11, color: C.textSub }}>Every</span>
                <input type="number" min="1" max="24" value={sc.every_n_hours}
                       onChange={e => setSched('every_n_hours', +e.target.value)}
                       style={{ ...inp, fontSize: 12, width: 60 }} />
                <span style={{ fontSize: 11, color: C.textSub }}>hours</span>
              </div>
              <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
                <span style={{ fontSize: 11, color: C.textSub }}>from</span>
                <input value={sc.start || ''} onChange={e => setSched('start', e.target.value)}
                       placeholder="12:00" style={{ ...inp, fontSize: 12, width: 70 }} />
                <span style={{ fontSize: 11, color: C.textSub }}>to</span>
                <input value={sc.end || ''} onChange={e => setSched('end', e.target.value)}
                       placeholder="23:00" style={{ ...inp, fontSize: 12, width: 70 }} />
              </div>
              <div style={{ fontSize: 10, color: C.textMuted, marginTop: 4 }}>
                Runs within the window each day. Clear both for round-the-clock. IST.
              </div>
            </>
          )}

          {sc.freq === 'monthly' && (() => {
            const mdays = sc.days || []
            return (
              <>
                <input value={mdays.join(', ')}
                       onChange={e => setSched('days', e.target.value.split(',').map(d => parseInt(d.trim(), 10)).filter(d => d >= 1 && d <= 31))}
                       placeholder="dates e.g. 1, 15, 28"
                       style={{ ...inp, fontSize: 12, marginBottom: 6 }} />
                <div style={{ fontSize: 10, color: C.textMuted, marginBottom: 6 }}>
                  One or more dates (1–31), comma-separated. 29–31 clamp to month end.
                </div>
              </>
            )
          })()}

          {sc.freq === 'weekly' && (() => {
            const days = sc.weekdays || []
            const toggle = (i) => setSched('weekdays',
              days.includes(i) ? days.filter(d => d !== i) : [...days, i].sort((a, b) => a - b))
            return (
              <div style={{ marginBottom: 6 }}>
                <div style={{ display: 'flex', gap: 4, flexWrap: 'wrap' }}>
                  {['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'].map((d, i) => (
                    <button key={i} onClick={() => toggle(i)} type="button"
                      style={{ padding: '4px 8px', fontSize: 11, borderRadius: 6, cursor: 'pointer',
                               border: `1px solid ${days.includes(i) ? C.primary : C.cardBorder}`,
                               background: days.includes(i) ? C.primary : '#fff',
                               color: days.includes(i) ? '#fff' : C.textSub, fontWeight: 600 }}>{d}</button>
                  ))}
                </div>
                <div style={{ display: 'flex', gap: 8, marginTop: 5 }}>
                  <button type="button" onClick={() => setSched('weekdays', [0, 1, 2, 3, 4])} style={presetBtn}>Mon–Fri</button>
                  <button type="button" onClick={() => setSched('weekdays', [0, 1, 2, 3, 4, 5, 6])} style={presetBtn}>Every day</button>
                  <button type="button" onClick={() => setSched('weekdays', [5, 6])} style={presetBtn}>Weekend</button>
                </div>
              </div>
            )
          })()}

          {['daily', 'weekly', 'monthly'].includes(sc.freq) && (
            <>
              <input value={(sc.times || []).join(', ')}
                     onChange={e => setSched('times', e.target.value.split(',').map(t => t.trim()).filter(Boolean))}
                     placeholder="07:00, 15:00"
                     style={{ ...inp, fontSize: 12 }} />
              <div style={{ fontSize: 10, color: C.textMuted, marginTop: 4 }}>
                One or more times, comma-separated. IST.
              </div>
            </>
          )}
          {sc.freq === 'once' && (
            <div style={{ fontSize: 10, color: C.textMuted, marginTop: 4 }}>Runs once, then stops. IST.</div>
          )}
        </TriggerCard>
        <TriggerCard active={form.trigger_type === 'event'} onClick={() => set('trigger_type', 'event')} icon={<Link2 size={14} />} title="When a process completes">
          <select value={form.trigger_event} onChange={e => set('trigger_event', e.target.value)} style={{ ...inp, fontSize: 12 }}>
            {events.map(ev => <option key={ev.event} value={ev.event}>{ev.label}</option>)}
          </select>
        </TriggerCard>
        <TriggerCard active={form.trigger_type === 'manual'} onClick={() => set('trigger_type', 'manual')} icon={<MousePointerClick size={14} />} title="Manual only">
          <div style={{ fontSize: 11, color: C.textMuted }}>Generate from the list.</div>
        </TriggerCard>
      </div>

      <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8 }}>
        <button onClick={onCancel} style={btn()}>Cancel</button>
        <button onClick={onSave} style={btn(C.primary, '#fff')}>{form.report_id ? 'Save changes' : 'Save report'}</button>
      </div>
    </div>
  )
}

const StatCard = ({ icon, label, value, tint, bg, active, onClick }) => (
  <div onClick={onClick} role="button" tabIndex={0}
       onKeyDown={e => { if (onClick && (e.key === 'Enter' || e.key === ' ')) { e.preventDefault(); onClick() } }}
       style={{ background: active ? bg : C.cardBg,
                border: `${active ? 2 : 1}px solid ${active ? tint : C.cardBorder}`, borderRadius: 12,
                padding: active ? '11px 13px' : '12px 14px', display: 'flex', alignItems: 'center', gap: 12,
                cursor: onClick ? 'pointer' : 'default', transition: 'border-color .12s, background .12s' }}>
    <div style={{ width: 34, height: 34, borderRadius: 9, background: bg, color: tint,
                  display: 'flex', alignItems: 'center', justifyContent: 'center', flexShrink: 0 }}>{icon}</div>
    <div>
      <div style={{ fontSize: 22, fontWeight: 800, lineHeight: 1, color: C.text }}>{value}</div>
      <div style={{ fontSize: 11, color: active ? tint : C.textMuted, marginTop: 3, fontWeight: active ? 600 : 400 }}>{label}</div>
    </div>
  </div>
)

const statusPill = (s) => ({
  display: 'inline-flex', alignItems: 'center', gap: 5, fontSize: 11, fontWeight: 600,
  padding: '3px 9px', borderRadius: 20, textTransform: 'capitalize',
  color: statusColor(s),
  background: s === 'completed' ? C.greenBg : s === 'failed' ? C.redBg
    : s === 'running' ? C.primaryLight
    : (s === 'partial' || s === 'skipped' || s === 'cancelled') ? C.amberBg : C.grayBg,
})

const DeliverChip = ({ active, icon, label, onClick }) => (
  <button type="button" onClick={onClick}
    style={{ display: 'inline-flex', alignItems: 'center', gap: 6, padding: '7px 14px',
             borderRadius: 8, cursor: 'pointer', fontSize: 13, fontWeight: 600,
             border: `${active ? 2 : 1}px solid ${active ? C.primary : C.cardBorder}`,
             background: active ? C.primaryLight : '#fff',
             color: active ? C.primary : C.textSub }}>
    {icon}{label}
    {active && <CheckCircle size={13} />}
  </button>
)

/** Centered popup shell. Click-outside / Esc closes; the body scrolls, not the page. */
function Modal({ title, onClose, width = 980, children }) {
  useEffect(() => {
    const onKey = (e) => { if (e.key === 'Escape') onClose() }
    window.addEventListener('keydown', onKey)
    const prev = document.body.style.overflow
    document.body.style.overflow = 'hidden'   // no scroll behind the popup
    return () => { window.removeEventListener('keydown', onKey); document.body.style.overflow = prev }
  }, [onClose])
  return (
    <div onMouseDown={e => { if (e.target === e.currentTarget) onClose() }}
         style={{ position: 'fixed', inset: 0, zIndex: 1000, background: 'rgba(15,23,42,.45)',
                  display: 'flex', alignItems: 'flex-start', justifyContent: 'center', padding: '32px 16px', overflowY: 'auto' }}>
      <div style={{ width: '100%', maxWidth: width, background: C.cardBg, borderRadius: 12,
                    boxShadow: '0 20px 50px rgba(0,0,0,.28)', display: 'flex', flexDirection: 'column', maxHeight: 'calc(100vh - 64px)' }}>
        <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 12,
                      padding: '14px 20px', borderBottom: `1px solid ${C.cardBorder}`, flexShrink: 0 }}>
          <h2 style={{ fontSize: 15, fontWeight: 800, margin: 0 }}>{title}</h2>
          <button onClick={onClose} title="Close (Esc)" style={iconBtn(C.textMuted)}><X size={16} /></button>
        </div>
        <div style={{ overflowY: 'auto', padding: '0 4px 4px' }}>{children}</div>
      </div>
    </div>
  )
}

/**
 * Run-with-parameters popup. Shows every proc/query step's variables prefilled
 * with the report's saved values, lets you change them (or add a brand-new
 * parameter) and run — WITHOUT editing the saved report. Overrides are sent
 * per step index, so two steps can take different values for the same name.
 */
function RunParamsDialog({ cfg, onCancel, onRun }) {
  const [rows, setRows] = useState(() =>
    (cfg.steps || []).map((s, i) => ({
      idx: i, type: s.type, name: s.name, label: s.label,
      params: Object.entries(s.params || {})
        .filter(([k]) => !(s.type === 'query' && k === 'sql'))   // never expose raw SQL here
        .map(([k, v]) => ({ name: k, value: v == null ? '' : String(v), allowed: null })),
    })))
  const [loading, setLoading] = useState(false)

  // Pull declared @params + their allowed-value lists for every proc step, so a
  // parameter the saved report never set can still be supplied at run time.
  const loadAll = async () => {
    setLoading(true)
    try {
      const next = await Promise.all(rows.map(async (r) => {
        if (r.type !== 'sql') return r
        try {
          const { data } = await reportGenAPI.procParams(r.name)
          const declared = data?.data || []
          const byName = Object.fromEntries(r.params.map(p => [p.name, p.value]))
          const merged = declared.map(d => ({ name: d.name, value: byName[d.name] ?? '', type: d.type, allowed: d.allowed }))
          // keep any extra params the report set that the proc no longer declares
          const dn = new Set(declared.map(d => d.name))
          return { ...r, params: [...merged, ...r.params.filter(p => !dn.has(p.name))] }
        } catch { return r }
      }))
      setRows(next)
    } finally { setLoading(false) }
  }
  useEffect(() => { loadAll() }, [])   // prefill on open

  const setP = (ri, pi, k, v) => setRows(rs => rs.map((r, i) =>
    i !== ri ? r : { ...r, params: r.params.map((p, j) => j === pi ? { ...p, [k]: v } : p) }))
  const addP = (ri) => setRows(rs => rs.map((r, i) =>
    i !== ri ? r : { ...r, params: [...r.params, { name: '', value: '', allowed: null }] }))
  const rmP = (ri, pi) => setRows(rs => rs.map((r, i) =>
    i !== ri ? r : { ...r, params: r.params.filter((_, j) => j !== pi) }))
  const toggleVal = (ri, pi, val) => setRows(rs => rs.map((r, i) => {
    if (i !== ri) return r
    return { ...r, params: r.params.map((p, j) => {
      if (j !== pi) return p
      const list = String(p.value || '').split(',').map(x => x.trim()).filter(Boolean)
      const at = list.indexOf(val)
      if (at >= 0) list.splice(at, 1); else list.push(val)
      return { ...p, value: list.join(',') }
    }) }
  }))

  const run = () => {
    // Send by step index so each step gets exactly its own values.
    const params = {}
    for (const r of rows) {
      const one = {}
      for (const p of r.params) {
        const n = String(p.name || '').trim()
        if (!n) continue
        one[n] = p.value === '' ? null : p.value   // blank = NULL (no filter)
      }
      if (Object.keys(one).length) params[String(r.idx)] = one
    }
    onRun(Object.keys(params).length ? params : null)
  }

  return (
    <div style={{ padding: 16 }}>
      <div style={{ fontSize: 11, color: C.textMuted, marginBottom: 12 }}>
        These values apply to <b>this run only</b> — the saved report is not changed.
        Blank = <b>NULL</b> (no filter). For multi-value parameters use a comma list, e.g. <code>M_JEANS,L_JEANS</code>.
        <button onClick={loadAll} disabled={loading} style={{ ...btn(), marginLeft: 10 }}>
          <RefreshCw size={12} className={loading ? 'spin' : ''} /> Reload parameters
        </button>
      </div>

      {rows.length === 0 && <div style={{ fontSize: 12, color: C.textMuted }}>This report has no steps.</div>}

      {rows.map((r, ri) => (
        <div key={ri} style={{ border: `1px solid ${C.cardBorder}`, borderRadius: 8, padding: 12, marginBottom: 10, background: '#f8fafc' }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 8 }}>
            <span style={{ fontSize: 10, fontWeight: 700, padding: '2px 8px', borderRadius: 4,
                           background: C.primaryLight, color: C.primary }}>{String(r.type).toUpperCase()}</span>
            <span style={{ fontFamily: 'monospace', fontSize: 12 }}>{r.name}</span>
            {r.label && <span style={{ fontSize: 11, color: C.textSub }}>→ <span style={{ fontFamily: 'monospace' }}>{r.label}</span></span>}
          </div>

          {r.params.length === 0 && (
            <div style={{ fontSize: 11, color: C.textMuted, marginBottom: 6 }}>No parameters for this step.</div>
          )}

          {r.params.map((p, pi) => (
            <div key={pi} style={{ display: 'flex', gap: 8, marginBottom: 6, alignItems: 'flex-start' }}>
              <span style={{ fontFamily: 'monospace', fontSize: 12, color: C.textSub, paddingTop: 7 }}>@</span>
              <input value={p.name} onChange={e => setP(ri, pi, 'name', e.target.value)} placeholder="param name"
                     style={{ ...inp, width: 190, fontFamily: 'monospace', fontSize: 12 }} />
              <span style={{ color: C.textMuted, paddingTop: 7 }}>=</span>
              <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
                <input value={p.value} onChange={e => setP(ri, pi, 'value', e.target.value)}
                       placeholder={p.allowed?.length ? 'blank = NULL — click values below, or type' : 'blank = NULL'}
                       style={{ ...inp, width: p.allowed?.length ? 340 : 240, fontSize: 12 }} />
                {p.allowed?.length > 0 && (
                  <div style={{ display: 'flex', flexWrap: 'wrap', gap: 4 }}>
                    {p.allowed.map(o => {
                      const list = String(p.value || '').split(',').map(x => x.trim()).filter(Boolean)
                      const pos = list.indexOf(o.value)
                      const on = pos >= 0
                      return (
                        <button key={o.value} type="button" onClick={() => toggleVal(ri, pi, o.value)} title={o.label}
                          style={{ display: 'inline-flex', alignItems: 'center', gap: 4, fontSize: 11,
                                   padding: '2px 8px', borderRadius: 20, cursor: 'pointer',
                                   border: `1px solid ${on ? C.primary : C.cardBorder}`,
                                   background: on ? C.primary : '#fff', color: on ? '#fff' : C.textSub }}>
                          {on && <span style={{ fontWeight: 700 }}>{pos + 1}</span>}{o.value}
                        </button>
                      )
                    })}
                  </div>
                )}
              </div>
              {p.type && <span style={{ fontSize: 10, color: C.textMuted, paddingTop: 8 }}>{p.type}</span>}
              <button onClick={() => rmP(ri, pi)} title="Remove for this run" style={{ ...iconBtn(C.textMuted), marginTop: 4 }}><X size={13} /></button>
            </div>
          ))}
          <button onClick={() => addP(ri)} style={btn()}><Plus size={12} /> Add parameter</button>
        </div>
      ))}

      <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8, marginTop: 12 }}>
        <button onClick={onCancel} style={btn()}>Cancel</button>
        <button onClick={run} style={btn(C.primary, '#fff')}><Play size={12} /> Run now</button>
      </div>
    </div>
  )
}

const Badge = ({ icon, text, bg, fg }) => (
  <span style={{ display: 'inline-flex', alignItems: 'center', gap: 4, fontSize: 11, fontWeight: 600,
                 padding: '3px 9px', borderRadius: 6, background: bg, color: fg }}>{icon}{text}</span>
)
const Field = ({ label, children }) => (
  <div><label style={lbl}>{label}</label>{children}</div>
)
const TriggerCard = ({ active, onClick, icon, title, children }) => (
  <div onClick={onClick} style={{ cursor: 'pointer', border: `${active ? 2 : 1}px solid ${active ? C.primary : C.cardBorder}`,
                                  borderRadius: 8, padding: 12 }}>
    <div style={{ display: 'flex', alignItems: 'center', gap: 6, fontSize: 12, fontWeight: 700, marginBottom: 8,
                  color: active ? C.text : C.textSub }}>{icon}{title}</div>
    {children}
  </div>
)

const th = { padding: '10px 12px', textAlign: 'left', fontWeight: 700, fontSize: 11, color: C.textSub, textTransform: 'uppercase', letterSpacing: 0.4 }
const td = { padding: '10px 12px', verticalAlign: 'middle' }
const lbl = { display: 'block', fontSize: 12, color: C.textSub, marginBottom: 4, fontWeight: 600 }
const inp = { width: '100%', padding: '7px 10px', borderRadius: 6, border: `1px solid ${C.cardBorder}`, fontSize: 13, outline: 'none', background: '#fff', color: C.text, boxSizing: 'border-box' }
const iconBtn = (color) => ({ background: 'none', border: 'none', cursor: 'pointer', padding: 4, color, display: 'inline-flex', alignItems: 'center', borderRadius: 4 })
const btn = (bg = '#fff', fg = C.textSub) => ({ padding: '7px 14px', borderRadius: 6, fontSize: 12, fontWeight: 600,
  border: `1px solid ${bg === '#fff' ? C.cardBorder : bg}`, background: bg, color: fg, cursor: 'pointer',
  display: 'inline-flex', alignItems: 'center', gap: 5 })

function fmtTime(iso) { return fmtDateTime(iso) }

function fmtDuration(ms) {
  if (ms == null || ms === '') return '—'
  const n = Number(ms)
  if (Number.isNaN(n)) return '—'
  if (n < 1000) return `${Math.round(n)} ms`
  if (n < 60000) return `${(n / 1000).toFixed(1)}s`
  const m = Math.floor(n / 60000)
  const s = Math.round((n % 60000) / 1000)
  return `${m}m ${s}s`
}
