/**
 * PendingDeliveryOrderPage — Daily DO qty entry tool
 * Upload a CSV or enter rows manually to record DO quantities issued by SAP.
 * Deducts from ARS_PEND_ALC and closes hold tracking rows.
 */
import { useState, useEffect, useCallback, useRef, useMemo } from 'react'
import { pendAlcAPI } from '@/services/api'
import ScopeNote from '@/components/rls/ScopeNote'
import useAuthStore from '@/store/authStore'
import { fmtDate, fmtDateTime, todayIst } from '@/utils/istTime'
import toast from 'react-hot-toast'
import { confirmDialog } from '@/components/ui/ConfirmDialog'
import {
  Upload, Plus, Trash2, Send, RefreshCw, CheckCircle, Truck, Download,
  Database, X, FileText,
} from 'lucide-react'

// Above this row count, switch to bulk mode (no editable table render).
const BULK_THRESHOLD = 100
// Uploads at or below this size skip the async/polling path entirely and
// hit /do-update synchronously — saves the full polling overhead for the
// common single-file daily DO entry.
const SYNC_FAST_LANE_MAX = 25000
// How often to poll an async job for status / progress updates.
const POLL_INTERVAL_MS = 500
// How many consecutive polling errors to tolerate before declaring a job
// failed. A single 502/504 from Cloudflare or a brief tab throttle used to
// kill a chunk while the backend job was still running fine. 5 × 500ms =
// ~2.5s of unbroken errors before we give up.
const POLL_ERROR_TOLERANCE = 5
// DO preview (2026-12-14): ask before Submit when the DO cancels this many open BDC lines (DO qty 0) or more
const DO_CANCEL_ASK = 1000
const nf = (v) => Math.round(Number(v) || 0).toLocaleString('en-IN')
// Said when a DO upload stops half-way
const DO_PART_SAVED = 'Look in Pending Allocation › Operations Log for what was saved.'

// Generate a per-upload session id so the whole upload rolls up to ONE
// ops_log row (revert covers the whole upload as a single unit).
const newSessionId = () =>
  `DO-${todayIst().replace(/-/g, '')}-` +
  Math.random().toString(16).slice(2, 8)

const C = {
  primary: '#4f46e5', blue: '#0891b2', green: '#16a34a',
  amber: '#d97706', red: '#dc2626', text: '#1e293b',
  textSub: '#64748b', textMuted: '#94a3b8', border: '#e2e8f0',
  bg: '#f8fafc', card: '#ffffff',
}

// `rdc` in the row state = the DISPATCH warehouse (the SAP DO's warehouse,
// matched against ARS_PEND_ALC.SRC_RDC). Sent to the backend as `src_rdc`.
const EMPTY_ROW = {
  rdc: '', st_cd: '', article_number: '',
  do_qty: '', do_number: '', allocation_number: '', alloc_type: '',
}

function parseCsv(text) {
  const lines = text.trim().split('\n')
  if (lines.length < 2) return []
  const hdr = lines[0].split(',').map(h => h.trim().toLowerCase())
  // Dispatch warehouse. Explicit SRC_RDC names win over the generic ones, so
  // a file carrying both SRC_RDC and RDC (store RDC) reads the dispatch WH.
  const srcIdx   = hdr.findIndex(h => ['src_rdc','src rdc','srcrdc','dispatch rdc','dispatch_rdc','dispatch wh','dispatch_wh'].includes(h))
  const rdcIdx   = srcIdx >= 0 ? srcIdx
                 : hdr.findIndex(h => ['rdc','source warehouse','source wh','warehouse','wh','vendor'].includes(h))
  const stIdx    = hdr.findIndex(h => ['st_cd','st code','store','store code','dest store','destination store','receiving store','werks'].includes(h))
  const artIdx   = hdr.findIndex(h => ['article_number','material no','material','matnr'].includes(h))
  const qtyIdx   = hdr.findIndex(h => ['do_qty','do qty','qty','quantity'].includes(h))
  const doIdx    = hdr.findIndex(h => ['do_number','do number','delivery order','do no'].includes(h))
  const allocIdx = hdr.findIndex(h => ['allocation_number','allocation number','allocation no','alloc_no','alloc no','alloc number'].includes(h))
  const atIdx    = hdr.findIndex(h => ['alloc_type','alloc type','alloctype','allocation_type','allocation type','type'].includes(h))
  if (rdcIdx < 0 || artIdx < 0 || qtyIdx < 0) return null
  return lines.slice(1).map(l => {
    const cols = l.split(',')
    // Optional Alloc_Type — FRESH/GRT scopes the FIFO deduction to matching
    // typed PEND rows; anything else (or absent) keeps type-agnostic FIFO.
    const rawType = atIdx >= 0 ? (cols[atIdx] || '').trim().toUpperCase() : ''
    return {
      rdc:               (cols[rdcIdx]  || '').trim(),
      st_cd:             stIdx >= 0    ? (cols[stIdx]    || '').trim() : '',
      article_number:    (cols[artIdx]  || '').trim(),
      do_qty:            (cols[qtyIdx]  || '').trim(),
      do_number:         doIdx >= 0    ? (cols[doIdx]    || '').trim() : '',
      allocation_number: allocIdx >= 0 ? (cols[allocIdx] || '').trim() : '',
      alloc_type:        ['FRESH','GRT','FA','CONS'].includes(rawType) ? rawType : '',   // FA / CONS: FA & CONS lines (2026-11-30)
    }
  // DO_QTY = 0 is allowed and means "cancel the matching open BDC" — the
  // backend flips ARS_BDC_HISTORY.STATUS to CANCELLED so the row drops out
  // of BDC IN FLIGHT and re-enters the next /bdc-generate. Negative qty is
  // still rejected (not a meaningful operation).
  }).filter(r => {
    if (!r.rdc || !r.article_number) return false
    const q = parseFloat(r.do_qty)
    return !isNaN(q) && q >= 0
  })
}

export default function PendingDeliveryOrderPage() {
  const can = useAuthStore(s => s.can)
  const canAdd = can('PAGE_PEND_DO_ENTRY', 'CREATE')
  const noAdd = canAdd ? undefined : "Needs the 'Add' permission on Daily DO Entry (Settings → Roles)"
  const [rows, setRows]             = useState([{ ...EMPTY_ROW }])
  const [submitting, setSubmitting] = useState(false)
  const [progress, setProgress]     = useState(null)  // { sent, total }
  const [result, setResult]         = useState(null)
  const [history, setHistory]       = useState([])
  const [histLoading, setHistLoading] = useState(false)
  // Bulk mode — for huge CSV uploads. Rows live in a ref to avoid re-rendering
  // 200k <input>s and freezing the browser.
  const bulkRowsRef                 = useRef(null)
  const [bulkMode, setBulkMode]     = useState(false)
  const [bulkCount, setBulkCount]   = useState(0)
  const [bulkPreview, setBulkPreview] = useState([])
  const fileRef = useRef()
  // FS-12 — session-wise deduction. deductionMethod controls how the backend
  // drains open PEND_ALC rows; non-FIFO methods require a target allocation
  // session (NOT the upload session_id above — that's the ops-log key).
  const [deductionMethod, setDeductionMethod] = useState('FIFO')
  const [targetSessionId, setTargetSessionId] = useState('')
  const [sessionOptions, setSessionOptions]   = useState(null) // null = not loaded
  const [sessionsLoading, setSessionsLoading] = useState(false)

  // Load open pend-alc sessions the first time a non-FIFO method is picked.
  useEffect(() => {
    if (deductionMethod === 'FIFO' || sessionOptions !== null || sessionsLoading) return
    setSessionsLoading(true)
    pendAlcAPI.sessions()
      .then(({ data }) => {
        // /pend-alc/sessions groups by (SESSION_ID, SOURCE) — dedupe to one
        // option per SESSION_ID, summing open pend qty across sources.
        const bySession = new Map()
        for (const s of (data?.data || [])) {
          const prev = bySession.get(s.session_id)
          if (prev) prev.pend_qty = (prev.pend_qty || 0) + (s.pend_qty || 0)
          else bySession.set(s.session_id, { ...s })
        }
        setSessionOptions([...bySession.values()])
      })
      .catch(() => {
        setSessionOptions([])
        toast.error('Could not load pending sessions for targeting')
      })
      .finally(() => setSessionsLoading(false))
  }, [deductionMethod, sessionOptions, sessionsLoading])

  const loadHistory = useCallback(async () => {
    setHistLoading(true)
    try {
      const { data } = await pendAlcAPI.doHistory(50)
      setHistory(data?.data || [])
    } catch { /* silent */ }
    finally { setHistLoading(false) }
  }, [])

  useEffect(() => { loadHistory() }, [loadHistory])

  const setRow = (i, field, val) => {
    setRows(prev => prev.map((r, idx) => idx === i ? { ...r, [field]: val } : r))
  }

  const addRow = () => setRows(prev => [...prev, { ...EMPTY_ROW }])

  const removeRow = (i) => setRows(prev => prev.filter((_, idx) => idx !== i))

  const exitBulkMode = () => {
    bulkRowsRef.current = null
    setBulkMode(false)
    setBulkCount(0)
    setBulkPreview([])
    setRows([{ ...EMPTY_ROW }])
  }

  const handleFile = (e) => {
    const file = e.target.files?.[0]
    if (!file) return
    const reader = new FileReader()
    reader.onload = ev => {
      const parsed = parseCsv(ev.target.result)
      if (!parsed) {
        toast.error('CSV must have columns: SRC_RDC (dispatch WH — or RDC / "Source Warehouse" / Vendor), Article_Number (or "Material No"), DO_QTY')
        return
      }
      if (parsed.length === 0) {
        toast.error('No valid rows found in CSV')
        return
      }
      if (parsed.length > BULK_THRESHOLD) {
        bulkRowsRef.current = parsed
        setBulkMode(true)
        setBulkCount(parsed.length)
        setBulkPreview(parsed.slice(0, 5))
        toast.success(`Loaded ${parsed.length.toLocaleString()} rows in bulk mode`)
      } else {
        setRows(parsed)
        toast.success(`Loaded ${parsed.length} rows from CSV`)
      }
    }
    reader.readAsText(file)
    e.target.value = ''
  }

  const buildPayload = (r) => ({
    src_rdc:        r.rdc.trim(),          // dispatch warehouse
    rdc:            r.rdc.trim(),          // same value — older backends read `rdc`
    article_number: r.article_number.trim(),
    do_qty:         parseFloat(r.do_qty),
    ...(r.st_cd?.trim()             ? { st_cd:             r.st_cd.trim() }             : {}),
    ...(r.do_number?.trim()         ? { do_number:         r.do_number.trim() }         : {}),
    ...(r.allocation_number?.trim() ? { allocation_number: r.allocation_number.trim() } : {}),
    ...(r.alloc_type?.trim()        ? { alloc_type:        r.alloc_type.trim().toUpperCase() } : {}),
  })

  const handleSubmit = async () => {
    const sourceRows = bulkMode ? (bulkRowsRef.current || []) : rows
    // DO_QTY=0 is a valid cancellation row (backend cancels the matching
    // open BDC); negative qty is rejected.
    const valid = sourceRows.filter(r => {
      if (!r.rdc || !r.article_number) return false
      const q = parseFloat(r.do_qty)
      return !isNaN(q) && q >= 0
    })
    if (!valid.length) {
      toast.error('No valid rows to submit (check SRC RDC, Article Number, and DO QTY ≥ 0)')
      return
    }
    // FS-12: non-FIFO deduction must name a target session (backend 400s too).
    if (deductionMethod !== 'FIFO' && !targetSessionId) {
      toast.error('Select a target session for the chosen deduction method')
      return
    }
    setSubmitting(true)
    setResult(null)
    const sessionId  = newSessionId()
    const totalRows  = valid.length

    // What this DO will do, before anything is saved (2026-12-14, DEV hand-off C.2 / C.3): the server runs the
    // DO on one transaction and rolls it back. Overflow (DO qty with no pending line to deduct from) or many open
    // BDC lines cancelled → the user confirms first.
    setProgress({ sent: 0, total: totalRows, message: 'Checking what this DO will do (nothing is saved yet)…' })
    let pv = null
    try {
      const { data } = await pendAlcAPI.doPreview({
        rows: valid.map(buildPayload),
        deduction_method: deductionMethod,
        ...(deductionMethod !== 'FIFO' ? { target_session_id: targetSessionId } : {}),
      })
      pv = data
    } catch (e) {
      const why = e.response?.data?.detail || e.message || 'request failed'
      setProgress(null)
      if (!await confirmDialog({
        tone: 'warn', title: 'The DO preview did not run',
        body: `${typeof why === 'string' ? why : 'request failed'} — submit without seeing what the DO will do?`,
        confirmLabel: 'Submit anyway',
      })) { setSubmitting(false); return }
    }
    if (pv && (pv.overflow_lines > 0 || pv.bdc_cancelled >= DO_CANCEL_ASK)) {
      setProgress(null)
      const ovf = pv.overflow || []
      if (!await confirmDialog({
        tone: 'warn',
        title: pv.overflow_lines > 0
          ? `${nf(pv.overflow_lines)} line(s) will not match any pending (${nf(pv.overflow_qty)} units)`
          : `This DO cancels ${nf(pv.bdc_cancelled)} open BDC lines`,
        body: `${nf(pv.lines)} DO lines, ${nf(pv.do_qty)} units: ${nf(pv.applied_qty)} units deduct pending `
          + `(${nf(pv.pend_rows_closed)} pending rows close).`,
        bullets: [
          ...(pv.overflow_lines > 0 ? [`DO qty with no pending line to deduct from: ${nf(pv.overflow_lines)} line(s), `
            + `${nf(pv.overflow_qty)} units — not saved anywhere`] : []),
          ...ovf.slice(0, 5).map(o => `${o.rdc} · ${o.st_cd || 'any store'} · ${o.art}: DO ${nf(o.do_qty)}, `
            + `pending ${nf(o.applied_qty)}, over ${nf(o.overflow_qty)}`),
          ...(pv.overflow_lines > 5 ? [`… and ${nf(pv.overflow_lines - 5)} more`] : []),
          `Open BDC lines: ${nf(pv.bdc_cancelled)} cancelled (no DO qty), ${nf(pv.bdc_confirmed)} confirmed `
            + `(BDC qty fully delivered), ${nf(pv.bdc_closed_short)} closed short`,
        ],
        confirmLabel: 'Submit DO',
      })) { setSubmitting(false); return }
    }
    setProgress({ sent: 0, total: totalRows, message: '' })

    let totalUpdated = 0
    let failureMsg   = null

    // Fast lane: small uploads go straight through the synchronous
    // /do-update — no job, no polling, no detection latency.
    if (totalRows <= SYNC_FAST_LANE_MAX) {
      try {
        const payload = {
          rows:             valid.map(buildPayload),
          session_id:       sessionId,
          is_first_chunk:   true,
          is_last_chunk:    true,
          deduction_method: deductionMethod,
          ...(deductionMethod !== 'FIFO' ? { target_session_id: targetSessionId } : {}),
        }
        const resp = await pendAlcAPI.doUpdate(payload)
        totalUpdated = resp.data?.updated_rows || 0
        setProgress({ sent: totalRows, total: totalRows, message: '' })
      } catch (e) {
        failureMsg = e.response?.data?.detail || e.message || 'request failed'
      }
    } else {
      // Async path: one POST, one job, resilient polling. The backend
      // /do-update-async accepts arbitrary row counts and slices internally
      // for memory + progress, so the frontend doesn't need to chunk.
      // POLL_ERROR_TOLERANCE consecutive errors are tolerated so a single
      // transient 502 from the edge no longer "fails" a job that is in
      // fact running to completion server-side.
      const waitForJob = (jobId) => new Promise((resolve, reject) => {
        let consecErrors = 0
        const timer = setInterval(async () => {
          try {
            const s = await pendAlcAPI.asyncJobStatus(jobId)
            consecErrors = 0
            const j = s.data?.data
            if (!j) return
            if (j.progress) {
              setProgress({ sent: 0, total: totalRows, message: j.progress })
            }
            if (j.status === 'completed') {
              clearInterval(timer); resolve(j)
            } else if (j.status === 'failed') {
              clearInterval(timer)
              reject(new Error(j.error || 'job failed'))
            }
          } catch (err) {
            if (++consecErrors >= POLL_ERROR_TOLERANCE) {
              clearInterval(timer); reject(err)
            }
          }
        }, POLL_INTERVAL_MS)
      })

      try {
        const payload = {
          rows:             valid.map(buildPayload),
          session_id:       sessionId,
          is_first_chunk:   true,
          is_last_chunk:    true,
          deduction_method: deductionMethod,
          ...(deductionMethod !== 'FIFO' ? { target_session_id: targetSessionId } : {}),
        }
        const startResp = await pendAlcAPI.doUpdateAsync(payload)
        const jobId = startResp.data?.job_id
        if (!jobId) throw new Error('No job_id from server')
        const finalJob = await waitForJob(jobId)
        totalUpdated = finalJob.result?.updated_rows || 0
        setProgress({ sent: totalRows, total: totalRows, message: '' })
      } catch (e) {
        failureMsg = e.response?.data?.detail || e.message || 'request failed'
      }
    }

    setResult({ submitted: totalRows, updated: totalUpdated,
                failures: failureMsg ? 1 : 0, reason: failureMsg || '' })
    if (!failureMsg) {
      toast.success(`DO update applied — ${totalUpdated.toLocaleString()} pending lines updated`)
      if (bulkMode) exitBulkMode()
      else setRows([{ ...EMPTY_ROW }])
    } else {
      toast.error(
        `DO upload failed after ${totalUpdated.toLocaleString()} pending lines were updated. ` +
        `Reason: ${failureMsg}. ${DO_PART_SAVED}`,
        { duration: 10000 }
      )
    }
    loadHistory()
    setSubmitting(false)
    setProgress(null)
  }

  const submittable = useMemo(() => {
    if (bulkMode) return bulkCount > 0
    return rows.some(r => {
      if (!r.rdc || !r.article_number) return false
      const q = parseFloat(r.do_qty)
      return !isNaN(q) && q >= 0
    })
  }, [bulkMode, bulkCount, rows])

  const fmt = (n) => typeof n === 'number'
    ? n.toLocaleString(undefined, { maximumFractionDigits: 0 }) : '—'

  const _inp = {
    fontSize: 10, padding: '4px 7px', border: `1px solid ${C.border}`,
    borderRadius: 4, width: '100%', outline: 'none',
  }

  return (
    <div style={{ padding: '16px 20px', fontFamily: 'Inter,system-ui,sans-serif',
                  fontSize: 11, color: C.text, background: C.bg, minHeight: '100vh' }}>

      {/* Header */}
      <div style={{ display: 'flex', alignItems: 'center', gap: 10, marginBottom: 14 }}>
        <Truck size={16} color={C.primary}/>
        <div style={{ fontSize: 13, fontWeight: 800, color: C.text }}>Daily DO Entry <ScopeNote className="ml-2" /></div>
        <div style={{ fontSize: 10, color: C.textMuted }}>
          Record SAP Delivery Order quantities to update pending allocation balances
        </div>
      </div>

      {/* Upload CSV */}
      <div style={{ background: C.card, border: `1px solid ${C.border}`, borderRadius: 8,
                    padding: 12, marginBottom: 12 }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 10, marginBottom: 8 }}>
          <div style={{ fontSize: 10, fontWeight: 700, color: C.textSub, letterSpacing: '.05em' }}>
            IMPORT FROM CSV
          </div>
          <div style={{ fontSize: 9, color: C.textMuted }}>
            Required: SRC_RDC (dispatch WH; RDC also accepted), Article_Number, DO_QTY — optional: ST_CD (dest store), DO_Number, Allocation_Number (links DO back to its BDC), Alloc_Type (FRESH, GRT, FA or CONS — the DO is taken only from pending lines of that type; blank = any type)
          </div>
        </div>
        <div style={{ fontSize: 9, color: C.amber, marginTop: 4,
                      padding: '4px 8px', background: '#fef3c7',
                      border: `1px solid ${C.amber}`, borderRadius: 4,
                      display: 'inline-block' }}>
          <strong>DO_QTY = 0</strong> cancels the matching open BDC (by Allocation_Number) — removes it from BDC IN FLIGHT and re-adds the row to the next BDC generation.
        </div>
        <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
          <button onClick={() => fileRef.current?.click()} disabled={!canAdd} title={noAdd}
            style={{ display: 'flex', alignItems: 'center', gap: 5, fontSize: 10,
                     padding: '5px 12px', borderRadius: 4, border: `1px solid ${C.primary}`,
                     background: '#fff', color: C.primary, cursor: canAdd ? 'pointer' : 'not-allowed', fontWeight: 600,
                     opacity: canAdd ? 1 : 0.5 }}>
            <Upload size={12}/> Choose CSV
          </button>
          {/* access: export-open — blank CSV template (headers + hard-coded sample rows, no data) */}
          <button onClick={() => {
            const csv = '﻿'
              + 'SRC_RDC,ST_CD,Article_Number,DO_QTY,DO_Number,Allocation_Number,Alloc_Type\n'
              + 'DW01,S001,1000000001,50,DO-2026-001,2526-001,FRESH\n'
              + 'DW01,S002,1000000001,30,DO-2026-001,2526-001,GRT\n'
              + 'DW02,S003,1000000002,120,DO-2026-002,2526-002,\n'
            const blob = new Blob([csv], { type: 'text/csv;charset=utf-8' })
            const url = URL.createObjectURL(blob)
            const a = document.createElement('a')
            a.href = url
            a.download = 'DO_Entry_Template.csv'
            document.body.appendChild(a)
            a.click()
            document.body.removeChild(a)
            setTimeout(() => URL.revokeObjectURL(url), 1000)
          }} style={{ display: 'flex', alignItems: 'center', gap: 5, fontSize: 10,
                      padding: '5px 12px', borderRadius: 4, border: `1px solid ${C.border}`,
                      background: '#fff', color: C.textSub, cursor: 'pointer', fontWeight: 600 }}>
            <Download size={12}/> Sample Template
          </button>
          {!bulkMode && (
            <div style={{ fontSize: 9, color: C.textMuted }}>
              or enter rows manually below
            </div>
          )}
          <input ref={fileRef} type="file" accept=".csv" onChange={handleFile}
            style={{ display: 'none' }}/>
          {/* FS-12 — deduction method + target session picker */}
          <div style={{ display: 'flex', alignItems: 'center', gap: 6, marginLeft: 'auto' }}>
            <span style={{ fontSize: 9, fontWeight: 700, color: C.textSub }}>Deduction:</span>
            <select value={deductionMethod}
              onChange={e => setDeductionMethod(e.target.value)}
              disabled={submitting}
              style={{ fontSize: 10, padding: '4px 6px', borderRadius: 4,
                       border: `1px solid ${C.border}`, background: '#fff',
                       color: C.text, outline: 'none' }}>
              <option value="FIFO">FIFO (default)</option>
              <option value="SESSION_FIRST">Target session first</option>
              <option value="SESSION_ONLY">Target session only</option>
            </select>
            {deductionMethod !== 'FIFO' && (
              <select value={targetSessionId}
                onChange={e => setTargetSessionId(e.target.value)}
                disabled={submitting || sessionsLoading}
                style={{ fontSize: 10, padding: '4px 6px', borderRadius: 4,
                         border: `1px solid ${targetSessionId ? C.border : C.amber}`,
                         background: '#fff', color: C.text, outline: 'none',
                         maxWidth: 260 }}>
                <option value="">
                  {sessionsLoading ? 'Loading sessions…' : '— select target session —'}
                </option>
                {(sessionOptions || []).map(s => (
                  <option key={s.session_id} value={s.session_id}>
                    {s.session_id} — pend {Math.round(s.pend_qty || 0).toLocaleString()}
                    {s.approved_at ? ` (${fmtDate(s.approved_at)})` : ''}
                  </option>
                ))}
              </select>
            )}
          </div>
        </div>
      </div>

      {/* BULK MODE — summary + preview, no editable table */}
      {bulkMode && (
        <div style={{ background: C.card, border: `1px solid ${C.border}`, borderRadius: 8,
                      padding: 16, marginBottom: 12 }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 10, marginBottom: 12 }}>
            <Database size={16} color={C.primary}/>
            <div>
              <div style={{ fontSize: 13, fontWeight: 700, color: C.text }}>
                Bulk upload mode — {bulkCount.toLocaleString()} rows ready
              </div>
              <div style={{ fontSize: 10, color: C.textMuted, marginTop: 2 }}>
                Editable table is hidden for {'>'}{BULK_THRESHOLD} rows. Submitted in a single background job with live progress.
              </div>
            </div>
            <div style={{ flex: 1 }}/>
            <button onClick={exitBulkMode} disabled={submitting}
              style={{ display: 'flex', alignItems: 'center', gap: 4, fontSize: 10,
                       padding: '4px 10px', borderRadius: 4, border: `1px solid ${C.border}`,
                       background: '#fff', color: C.textSub, cursor: 'pointer',
                       opacity: submitting ? 0.5 : 1 }}>
              <X size={11}/> Clear & Switch to Manual
            </button>
          </div>
          <div style={{ fontSize: 9, fontWeight: 700, color: C.textSub,
                        letterSpacing: '.05em', marginBottom: 6 }}>
            <FileText size={10} style={{ display: 'inline', marginRight: 4, verticalAlign: 'middle' }}/>
            FIRST 5 ROWS (preview)
          </div>
          <div style={{ overflowX: 'auto' }}>
            <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 10 }}>
              <thead>
                <tr style={{ background: C.bg }}>
                  {['SRC RDC','ST_CD','Article','DO Qty','DO Number','Alloc No','Type'].map(h => (
                    <th key={h} style={{ padding: '5px 8px', textAlign: 'left',
                                          fontSize: 9, fontWeight: 700, color: C.textSub,
                                          letterSpacing: '.05em',
                                          borderBottom: `1px solid ${C.border}` }}>
                      {h}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {bulkPreview.map((r, i) => (
                  <tr key={i} style={{ borderBottom: `1px solid ${C.border}` }}>
                    <td style={{ padding: '4px 8px' }}>{r.rdc}</td>
                    <td style={{ padding: '4px 8px' }}>{r.st_cd}</td>
                    <td style={{ padding: '4px 8px', fontFamily: 'monospace' }}>{r.article_number}</td>
                    <td style={{ padding: '4px 8px', textAlign: 'right' }}>{r.do_qty}</td>
                    <td style={{ padding: '4px 8px', fontFamily: 'monospace', color: C.textMuted }}>{r.do_number}</td>
                    <td style={{ padding: '4px 8px', fontFamily: 'monospace', color: C.textMuted }}>{r.allocation_number}</td>
                    <td style={{ padding: '4px 8px' }}>
                      {r.alloc_type
                        ? <span style={{ fontSize: 8, fontWeight: 700, padding: '2px 6px', borderRadius: 3,
                                         background: (r.alloc_type === 'GRT' ? C.amber : (r.alloc_type === 'FA' || r.alloc_type === 'CONS') ? '#7c3aed' : C.green) + '22',
                                         color: r.alloc_type === 'GRT' ? C.amber : (r.alloc_type === 'FA' || r.alloc_type === 'CONS') ? '#7c3aed' : C.green }}>
                            {r.alloc_type}
                          </span>
                        : <span style={{ color: C.textMuted }}>—</span>}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {bulkCount > 5 && (
            <div style={{ fontSize: 9, color: C.textMuted, marginTop: 6, fontStyle: 'italic' }}>
              … {(bulkCount - 5).toLocaleString()} more rows hidden
            </div>
          )}
          {/* Submit button for bulk mode */}
          <div style={{ display: 'flex', gap: 8, marginTop: 14, alignItems: 'center' }}>
            <div style={{ flex: 1 }}/>
            <button onClick={handleSubmit} disabled={submitting || !submittable || !canAdd} title={noAdd}
              style={{ display: 'flex', alignItems: 'center', gap: 5, fontSize: 11, fontWeight: 700,
                       padding: '8px 22px', borderRadius: 5, border: 'none',
                       background: (submitting || !submittable || !canAdd) ? C.textMuted : C.primary,
                       color: '#fff', cursor: (submitting || !submittable || !canAdd) ? 'not-allowed' : 'pointer' }}>
              {submitting
                ? <><RefreshCw size={12} style={{ animation: 'spin 1s linear infinite' }}/> Submitting…</>
                : <><Send size={12}/> Submit DO Update ({bulkCount.toLocaleString()} rows)</>}
            </button>
          </div>
        </div>
      )}

      {/* Progress bar (shown during submit). When the backend job reports
          progress like "applied 125,000 / 213,050 rows", parse it to drive
          the bar; otherwise fall back to the client's sent/total counters. */}
      {progress && (() => {
        let sent  = progress.sent  || 0
        let total = progress.total || 0
        if (progress.message) {
          const m = progress.message.match(/([\d,]+)\s*\/\s*([\d,]+)/)
          if (m) {
            sent  = parseInt(m[1].replace(/,/g, ''), 10) || sent
            total = parseInt(m[2].replace(/,/g, ''), 10) || total
          }
        }
        const pct = total > 0 ? Math.min(100, (sent / total) * 100) : 0
        return (
          <div style={{ background: C.card, border: `1px solid ${C.primary}`, borderRadius: 8,
                        padding: 12, marginBottom: 12 }}>
            <div style={{ display: 'flex', justifyContent: 'space-between',
                          fontSize: 10, fontWeight: 600, color: C.text, marginBottom: 6 }}>
              <span>{progress.message || 'Uploading…'}</span>
              <span>{sent.toLocaleString()} / {total.toLocaleString()} rows</span>
            </div>
            <div style={{ background: C.bg, borderRadius: 4, overflow: 'hidden', height: 6 }}>
              <div style={{
                width: `${pct}%`,
                height: '100%', background: C.primary,
                transition: 'width 0.3s ease',
              }}/>
            </div>
          </div>
        )
      })()}

      {/* MANUAL MODE — editable table */}
      {!bulkMode && (
      <div style={{ background: C.card, border: `1px solid ${C.border}`, borderRadius: 8,
                    padding: 12, marginBottom: 12 }}>
        <div style={{ fontSize: 10, fontWeight: 700, color: C.textSub,
                      letterSpacing: '.05em', marginBottom: 8 }}>DELIVERY ORDER ROWS</div>
        <table style={{ width: '100%', borderCollapse: 'collapse' }}>
          <thead>
            <tr style={{ background: C.bg }}>
              {['SRC RDC (Dispatch WH)', 'ST_CD (Dest Store)', 'Article Number (VAR_ART)', 'DO Qty', 'DO Number (optional)', 'Allocation No. (optional)', 'Type (optional)', ''].map((h, i) => (
                <th key={i} style={{ padding: '6px 8px', textAlign: 'left', fontSize: 9,
                                     fontWeight: 700, color: C.textSub, letterSpacing: '.05em',
                                     borderBottom: `1px solid ${C.border}` }}>
                  {h}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {rows.map((r, i) => (
              <tr key={i} style={{ borderBottom: `1px solid ${C.border}` }}>
                <td style={{ padding: '4px 6px', width: '18%' }}>
                  <input value={r.rdc} onChange={e => setRow(i, 'rdc', e.target.value)}
                    placeholder="e.g. DW01" style={_inp}/>
                </td>
                <td style={{ padding: '4px 6px', width: '15%' }}>
                  <input value={r.st_cd || ''} onChange={e => setRow(i, 'st_cd', e.target.value)}
                    placeholder="e.g. S001" style={_inp}/>
                </td>
                <td style={{ padding: '4px 6px', width: '30%' }}>
                  <input value={r.article_number}
                    onChange={e => setRow(i, 'article_number', e.target.value)}
                    placeholder="e.g. 1234567890" style={{ ..._inp, fontFamily: 'monospace' }}/>
                </td>
                <td style={{ padding: '4px 6px', width: '12%' }}>
                  <input type="number" min="0" step="1"
                    value={r.do_qty} onChange={e => setRow(i, 'do_qty', e.target.value)}
                    placeholder="0" style={{ ..._inp, textAlign: 'right' }}/>
                </td>
                <td style={{ padding: '4px 6px', width: '15%' }}>
                  <input value={r.do_number || ''} onChange={e => setRow(i, 'do_number', e.target.value)}
                    placeholder="e.g. DO-2026-001" style={{ ..._inp, fontFamily: 'monospace', fontSize: 9 }}/>
                </td>
                <td style={{ padding: '4px 6px', width: '13%' }}>
                  <input value={r.allocation_number || ''} onChange={e => setRow(i, 'allocation_number', e.target.value)}
                    placeholder="e.g. 2526-001" style={{ ..._inp, fontFamily: 'monospace', fontSize: 9 }}/>
                </td>
                <td style={{ padding: '4px 6px', width: '8%' }}>
                  <select value={r.alloc_type || ''}
                    onChange={e => setRow(i, 'alloc_type', e.target.value)}
                    title="Blank = deduct from any type (FIFO as before)" style={_inp}>
                    <option value="">Any</option>
                    <option value="FRESH">FRESH</option>
                    <option value="GRT">GRT</option>
                    <option value="FA">FA</option>
                    <option value="CONS">CONS</option>
                  </select>
                </td>
                <td style={{ padding: '4px 6px', textAlign: 'center' }}>
                  {rows.length > 1 && (
                    <button onClick={() => removeRow(i)}
                      style={{ background: 'none', border: 'none', cursor: 'pointer',
                               color: C.red, padding: 2 }}>
                      <Trash2 size={12}/>
                    </button>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
        <div style={{ display: 'flex', gap: 8, marginTop: 10, alignItems: 'center' }}>
          <button onClick={addRow}
            style={{ display: 'flex', alignItems: 'center', gap: 4, fontSize: 10,
                     padding: '4px 10px', borderRadius: 4, border: `1px solid ${C.border}`,
                     background: '#fff', color: C.textSub, cursor: 'pointer' }}>
            <Plus size={11}/> Add Row
          </button>
          <div style={{ flex: 1 }}/>
          <button onClick={handleSubmit} disabled={submitting || !submittable || !canAdd} title={noAdd}
            style={{ display: 'flex', alignItems: 'center', gap: 5, fontSize: 11, fontWeight: 700,
                     padding: '6px 18px', borderRadius: 5, border: 'none',
                     background: (submitting || !submittable || !canAdd) ? C.textMuted : C.primary,
                     color: '#fff', cursor: (submitting || !submittable || !canAdd) ? 'not-allowed' : 'pointer' }}>
            {submitting
              ? <><RefreshCw size={12} style={{ animation: 'spin 1s linear infinite' }}/> Updating…</>
              : <><Send size={12}/> Submit DO Update</>}
          </button>
        </div>
      </div>
      )}

      {/* Result banner */}
      {result && (
        <div style={{
            background: result.failures ? '#fef2f2' : '#f0fdf4',
            border: `1px solid ${result.failures ? '#fecaca' : '#bbf7d0'}`,
            borderRadius: 8,
            padding: '10px 14px', marginBottom: 12,
            display: 'flex', alignItems: 'center', gap: 8 }}>
          <CheckCircle size={14} color={result.failures ? C.red : C.green}/>
          <span style={{ fontSize: 10, fontWeight: 600,
                         color: result.failures ? C.red : C.green }}>
            DO update {result.failures ? 'partially applied' : 'applied'} —
            &nbsp;{result.submitted.toLocaleString()} rows submitted,&nbsp;
            {result.updated.toLocaleString()} pending lines updated
            {result.failures ? `. Reason: ${result.reason}. ${DO_PART_SAVED}` : ''}
          </span>
        </div>
      )}

      {/* History */}
      <div style={{ background: C.card, border: `1px solid ${C.border}`, borderRadius: 8,
                    padding: 12 }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 8 }}>
          <div style={{ fontSize: 10, fontWeight: 700, color: C.textSub, letterSpacing: '.05em' }}>
            RECENT DO DEDUCTIONS
          </div>
          <button onClick={loadHistory} disabled={histLoading}
            style={{ background: 'none', border: 'none', cursor: 'pointer', color: C.textMuted }}>
            <RefreshCw size={11} style={{ animation: histLoading ? 'spin 1s linear infinite' : 'none' }}/>
          </button>
        </div>
        {histLoading ? (
          <div style={{ padding: 20, textAlign: 'center', color: C.textMuted }}>Loading…</div>
        ) : !history.length ? (
          <div style={{ padding: 20, textAlign: 'center', color: C.textMuted }}>
            No DO deductions recorded yet.
          </div>
        ) : (
          <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 10 }}>
            <thead>
              <tr style={{ background: C.bg }}>
                {['SRC RDC','STORE RDC','ST_CD','ARTICLE','MAJ_CAT','ALLOC','DO QTY','PEND','STATUS','LAST DO'].map(h => (
                  <th key={h} style={{ padding: '6px 10px', textAlign: 'left', fontSize: 9,
                                       fontWeight: 700, color: C.textSub, letterSpacing: '.05em',
                                       borderBottom: `1px solid ${C.border}` }}>{h}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {history.map((r, i) => (
                <tr key={i} style={{ borderBottom: `1px solid ${C.border}`,
                                     background: r.is_closed ? '#f0fdf4' : (i % 2 === 0 ? '#fff' : C.bg) }}>
                  <td style={{ padding: '5px 10px', fontWeight: 600 }}>{r.src_rdc || '—'}</td>
                  <td style={{ padding: '5px 10px', color: C.textSub }}>{r.rdc || '—'}</td>
                  <td style={{ padding: '5px 10px' }}>{r.st_cd || '—'}</td>
                  <td style={{ padding: '5px 10px', fontFamily: 'monospace', fontSize: 9 }}>
                    {r.article_number}
                  </td>
                  <td style={{ padding: '5px 10px' }}>{r.maj_cat || '—'}</td>
                  <td style={{ padding: '5px 10px', textAlign: 'right' }}>{fmt(r.alloc_qty)}</td>
                  <td style={{ padding: '5px 10px', textAlign: 'right', color: C.green }}>
                    {fmt(r.do_qty)}
                  </td>
                  <td style={{ padding: '5px 10px', textAlign: 'right', fontWeight: 700,
                               color: r.pend_qty > 0 ? C.amber : C.green }}>
                    {fmt(r.pend_qty)}
                  </td>
                  <td style={{ padding: '5px 10px' }}>
                    <span style={{ fontSize: 8, fontWeight: 700, padding: '2px 6px', borderRadius: 3,
                                   background: r.is_closed ? '#dcfce7' : '#fef3c7',
                                   color: r.is_closed ? C.green : C.amber }}>
                      {r.is_closed ? 'CLOSED' : 'OPEN'}
                    </span>
                  </td>
                  <td style={{ padding: '5px 10px', fontSize: 9, color: C.textMuted, whiteSpace: 'nowrap' }}>
                    {fmtDateTime(r.last_do_at, { seconds: false })}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>

      <style>{`@keyframes spin { to { transform: rotate(360deg) } }`}</style>
    </div>
  )
}
