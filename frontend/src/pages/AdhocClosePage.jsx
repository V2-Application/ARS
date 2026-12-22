/**
 * AdhocClosePage — Adhoc-close PEND_ALC rows + cancel their open BDC.
 *
 * Use case: bot stamped a BDC for an article that has no MSA stock (or for
 * any other reason the line should not ship). Per row (SRC_RDC, ST_CD, ARTICLE):
 *   - SESSION (REQUIRED, user 2026-11-26): the approve session whose pending is
 *     cancelled — a cancel always names its allocation. Fill sessions turns rows
 *     without one into one row per session with pending (QTY shared oldest first).
 *   - QTY (optional): cancel only that many pieces, oldest pending first; blank =
 *     all pending; more than pending = the extra is ignored. Needs a store code.
 * A pending row whose whole pending goes is closed (IS_CLOSED=1); the row where
 * a QTY runs out keeps the rest (its ALLOC_QTY is cut). An OPEN BDC line is
 * cancelled only when nothing stays pending for its key (any session).
 * Check = the same work without writing (dry run); a row whose session has
 * nothing pending while others do says so ("Not in this session").
 *
 * Logged as OP_TYPE='ADHOC_CLOSE' — revertable from the Operations Log.
 */
import { useState, useRef, useEffect, useMemo } from 'react'
import { pendAlcAPI } from '@/services/api'
import useAuthStore from '@/store/authStore'
import toast from 'react-hot-toast'
import {
  Upload, Plus, Trash2, Send, XCircle, FileText, AlertTriangle, RefreshCw, Download, SearchCheck, X,
} from 'lucide-react'
import { GhTable, Kpi, Fig, saveBlob } from '@/components/reports/GhTable'
import { fmtDate, fmtDateTime } from '@/utils/istTime'
import { promptDialog, confirmDialog } from '@/components/ui/ConfirmDialog'

const PAGE = 'PAGE_PEND_ADHOC_CLOSE'
const PREFS = 'adhocClose.table.'

const C = {
  primary: '#4f46e5', blue: '#0891b2', green: '#16a34a',
  amber: '#d97706', red: '#dc2626', text: '#1e293b',
  textSub: '#64748b', textMuted: '#94a3b8', border: '#e2e8f0',
  bg: '#f8fafc', card: '#ffffff',
}

// `rdc` in the row state = the DISPATCH warehouse (sent as `src_rdc`).
const EMPTY_ROW = { rdc: '', st_cd: '', article_number: '', session_id: '', qty: '', reason: '' }

const STATUS_LABEL = {
  NOT_IN_SESSION:      'Not in this session',
  NOTHING_PENDING:     'Nothing pending',
  TAKEN_BY_OTHER_LINE: 'Taken by an earlier row',
  CLOSED_ALL:          'All pending closed',
  QTY_CANCELLED:       'QTY cancelled',
  EXTRA_IGNORED:       'Pending cancelled, extra ignored',
}
const STATUS_TONE = {
  NOT_IN_SESSION: C.amber, NOTHING_PENDING: C.textMuted, TAKEN_BY_OTHER_LINE: C.textMuted,
  CLOSED_ALL: C.red, QTY_CANCELLED: C.green, EXTRA_IGNORED: C.amber,
}
// "20261124_132116_952: 12 · MANUAL-…: 4" — a row's pending in other sessions, oldest first
const othersText = (list) => (list || []).map(o => `${o.session_id}: ${n0(o.pending)}`).join(' · ')
const NEED_SESSION = 'SESSION is required — the session the allocation came from (Fill sessions fills it)'

const n0 = (v) => Math.round(Number(v) || 0).toLocaleString('en-IN')

/* FastAPI `detail` is not always a string — the blank-ST_CD guard on
 * /pend-alc/close-rows returns an OBJECT ({detail, wildcard_rows,
 * wildcard_count}). Passing that straight to toast.error() made React throw
 * "Objects are not valid as a React child"; because <Toaster> lives at the
 * app root (main.jsx), outside every ErrorBoundary, the throw unmounted the
 * whole app — the page just went blank. Always coerce to a string. */
function errText(e, fallback) {
  const d = e?.response?.data?.detail
  if (typeof d === 'string' && d.trim()) return d
  if (d && typeof d === 'object') {
    const inner = typeof d.detail === 'string' ? d.detail : null
    const n = d.wildcard_count
    if (inner) return n ? `${inner} (${n} key(s) affected)` : inner
  }
  if (typeof e?.message === 'string' && e.message) return e.message
  return fallback
}

// A failed blob download carries its JSON error as a Blob — read it first.
async function blobErrText(e, fallback) {
  const d = e?.response?.data
  if (d instanceof Blob) {
    try {
      const j = JSON.parse(await d.text())
      return errText({ response: { data: j } }, fallback)
    } catch { /* not JSON */ }
  }
  return errText(e, fallback)
}

// Same checks as the backend (normalise_adhoc_close_rows) so the page says it first.
function rowProblems(r) {
  const out = []
  if (!String(r.session_id || '').trim()) out.push(NEED_SESSION)
  const q = String(r.qty ?? '').trim().replace(/,/g, '')
  if (q) {
    const n = Number(q)
    if (!Number.isFinite(n)) out.push('QTY is not a number')
    else if (n <= 0) out.push('QTY must be more than 0 (leave it blank to close all pending)')
    else if (!Number.isInteger(n)) out.push('QTY must be a whole number of pieces')
    if (!String(r.st_cd || '').trim()) out.push('QTY needs a store code (ST_CD) — a blank store can only close all pending')
  }
  return out
}

function parseCsv(text) {
  const lines = text.trim().split('\n')
  if (lines.length < 2) return []
  const norm = h => h.trim().toLowerCase()
                     .replace(/^﻿/, '')
                     .replace(/[\s\-.]+/g, '_')
                     .replace(/_+/g, '_')
  const hdr = lines[0].split(',').map(norm)
  const idx = (...names) => hdr.findIndex(h => names.includes(h))
  // Dispatch warehouse — SRC_RDC (preferred) or the older RDC column.
  const srcIdx = idx('src_rdc', 'srcrdc', 'dispatch_rdc', 'dispatch_wh')
  const rdcIdx = srcIdx >= 0 ? srcIdx : idx('rdc', 'source_warehouse', 'warehouse', 'wh')
  const stIdx  = idx('st_cd', 'st_code', 'store', 'store_code', 'werks')
  const artIdx = idx('article_number', 'article', 'material_no', 'material', 'matnr', 'var_art')
  const sidIdx = idx('session_id', 'session')
  const qtyIdx = idx('qty', 'close_qty', 'cancel_qty')
  const remIdx = idx('reason', 'remark', 'remarks', 'note', 'notes', 'comment')
  if (rdcIdx < 0 || artIdx < 0) return null
  const out = []
  for (let i = 1; i < lines.length; i++) {
    const cols = lines[i].split(',')
    const get = (i) => i >= 0 ? (cols[i] || '').trim() : ''
    const r = {
      rdc:            get(rdcIdx),
      st_cd:          get(stIdx),
      article_number: get(artIdx),
      session_id:     get(sidIdx),
      qty:            get(qtyIdx),
      reason:         get(remIdx),
    }
    if (r.rdc && r.article_number) out.push(r)
  }
  return out
}

export default function AdhocClosePage() {
  const can = useAuthStore(s => s.can)
  const canClose = can(PAGE, 'DELETE')
  const noClose = canClose ? undefined : "Needs the 'Delete' (adhoc close) permission on Adhoc Close (Settings → Roles)"
  const [rows, setRows]             = useState([{ ...EMPTY_ROW }])
  const [globalReason, setGlobalReason] = useState('')
  const [submitting, setSubmitting] = useState(false)   // false | 'check' | 'close' | 'fill' | 'checkFile' | 'file' | 'fillFile'
  const [result, setResult]         = useState(null)
  const [fillNote, setFillNote]     = useState(null)     // what the last Fill sessions did
  const [detail, setDetail]         = useState(null)     // { title, rows }
  const [sessions, setSessions]     = useState([])
  // File upload mode (no row editor needed)
  const [file, setFile]             = useState(null)
  const [fileRows, setFileRows]     = useState(null)
  const fileRef = useRef()

  // Sessions with open pending — suggestions for the SESSION cells.
  useEffect(() => {
    let live = true
    pendAlcAPI.sessions()
      .then(({ data }) => { if (live) setSessions(Array.isArray(data?.data) ? data.data : []) })
      .catch(() => {})
    return () => { live = false }
  }, [])

  // a changed key or session drops the "pending in session" note Fill sessions left
  const setRow = (i, k, v) => setRows(prev => {
    const next = [...prev]
    next[i] = { ...next[i], [k]: v, ...(k === 'qty' || k === 'reason' ? {} : { pending: undefined }) }
    return next
  })
  const addRow    = () => setRows(prev => [...prev, { ...EMPTY_ROW }])
  const removeRow = (i) => setRows(prev => prev.filter((_, j) => j !== i))
  const clearAll  = () => { setRows([{ ...EMPTY_ROW }]); setFillNote(null) }

  // access: export-open — blank CSV template (headers + hard-coded sample rows, no data)
  const downloadTemplate = () => {
    const csv =
      'SRC_RDC,ST_CD,ARTICLE_NUMBER,SESSION_ID,QTY,REASON\n' +
      'DH24,V001,1110112278002,20261124_132116_952,,Close all of this session\'s pending\n' +
      'DH24,V003,1110112278004,20261124_132116_952,5,Cancel 5 pcs only\n' +
      'DH24,V002,1110112278003,MANUAL-20261124-d05bf3,,Manual Entry session\n' +
      'DH24,,1110112278002,20261124_132116_952,,No MSA stock - every store of this session\n'
    const blob = new Blob([csv], { type: 'text/csv;charset=utf-8;' })
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = 'adhoc_close_template.csv'
    document.body.appendChild(a)
    a.click()
    document.body.removeChild(a)
    URL.revokeObjectURL(url)
  }

  const validRows = rows.filter(r => r.rdc.trim() && r.article_number.trim())
  const problems = rows
    .map((r, i) => ({ i, list: (r.rdc.trim() && r.article_number.trim()) ? rowProblems(r) : [] }))
    .filter(p => p.list.length)
  const badRow = new Set(problems.map(p => p.i))
  const blocked = validRows.length === 0 || problems.length > 0
  const noSession = validRows.filter(r => !r.session_id?.trim()).length
  // Fill sessions only needs the other checks to pass (a missing session is what it fills)
  const fillBlocked = noSession === 0 || problems.some(p => p.list.some(m => m !== NEED_SESSION))

  const payloadRows = () => validRows.map(r => {
    const q = String(r.qty ?? '').trim().replace(/,/g, '')
    return {
      src_rdc:        r.rdc.trim(),        // dispatch warehouse
      rdc:            r.rdc.trim(),        // same value — older backends read `rdc`
      article_number: r.article_number.trim(),
      ...(r.st_cd?.trim()      ? { st_cd:      r.st_cd.trim() }      : {}),
      ...(r.session_id?.trim() ? { session_id: r.session_id.trim() } : {}),
      ...(q                    ? { qty:        Number(q) }           : {}),
      ...(r.reason?.trim()     ? { reason:     r.reason.trim() }     : {}),
    }
  })

  // CSV → preview only (don't auto-submit — let the user click Submit File)
  const onPickFile = (e) => {
    const f = e.target.files?.[0]
    setFile(f || null); setFileRows(null); setResult(null)
    if (!f) return
    if (!/\.(csv)$/i.test(f.name)) {
      // Excel uploads go through the backend (it handles xlsx). We still
      // give a quick row-count preview for CSV; for Excel we just show the
      // filename and trust the backend.
      return
    }
    const reader = new FileReader()
    reader.onload = (ev) => {
      const parsed = parseCsv(String(ev.target?.result || ''))
      if (parsed === null) {
        toast.error('CSV missing required columns: SRC_RDC (or RDC), ARTICLE_NUMBER')
        setFile(null); if (fileRef.current) fileRef.current.value = ''
        return
      }
      setFileRows(parsed)
    }
    reader.readAsText(f)
  }

  // Rows without a session → one row per session that has pending (read only; nothing closes).
  const fillRows = async () => {
    if (fillBlocked) return
    setSubmitting('fill'); setFillNote(null)
    try {
      const { data } = await pendAlcAPI.fillSessions({ rows: payloadRows() })
      const out = (data.rows || []).map(r => ({
        ...EMPTY_ROW, rdc: r.src_rdc, st_cd: r.st_cd || '', article_number: r.article_number,
        session_id: r.session_id || '', qty: r.qty == null ? '' : String(r.qty), reason: r.reason || '',
        pending: r.pending,
      }))
      setRows(out.length ? out : [{ ...EMPTY_ROW }])
      setFillNote({ filled: data.rows_filled, out: out.length, extra: data.extra_ignored || 0,
                    nothing: data.nothing_pending || [] })
      toast.success(`${n0(data.rows_filled)} row(s) filled — ${n0(out.length)} row(s) now` +
        ((data.nothing_pending || []).length ? ` · ${(data.nothing_pending || []).length} with nothing pending taken out` : ''))
    } catch (e) {
      toast.error(errText(e, 'Fill sessions failed'))
    } finally {
      setSubmitting(false)
    }
  }

  const checkRows = async () => {
    if (blocked) return
    setSubmitting('check'); setResult(null)
    try {
      const { data } = await pendAlcAPI.closeRows({
        reason: globalReason.trim() || null, dry_run: true, rows: payloadRows(),
      })
      setResult(data)
    } catch (e) {
      toast.error(errText(e, 'Check failed'))
    } finally {
      setSubmitting(false)
    }
  }

  const submitRows = async () => {
    if (validRows.length === 0) {
      toast.error('Add at least one row with SRC RDC + ARTICLE_NUMBER')
      return
    }
    if (problems.length) { toast.error('Fix the rows marked in red first'); return }
    // Blank ST_CD = close EVERY store for that (SRC_RDC, ARTICLE). The backend
    // refuses such rows unless confirm_close_all_stores is set, so ask for
    // that consent here and pass the flag — without it the request always
    // 400s and the feature simply cannot be used store-wildcard.
    const wildcardRows = validRows.filter(r => !r.st_cd?.trim())
    const qtyRows  = validRows.filter(r => String(r.qty ?? '').trim()).length
    const allRows  = validRows.length - qtyRows
    const nSess    = new Set(validRows.map(r => r.session_id.trim())).size
    if (wildcardRows.length && !await confirmDialog({
      tone: 'danger',
      title: `${wildcardRows.length} row(s) have a blank store code (ST_CD)`,
      body: "Those close the article across ALL stores of the SRC RDC in the row's session, not one store:",
      bullets: [
        ...wildcardRows.slice(0, 10).map(r => `SRC RDC ${r.rdc.trim()} · article ${r.article_number.trim()} · session ${r.session_id.trim()}`),
        ...(wildcardRows.length > 10 ? [`… and ${wildcardRows.length - 10} more`] : []),
      ],
      confirmLabel: 'Yes, all stores',
    })) return
    const remarks = await askRemarks(`Adhoc-close ${validRows.length} row(s)?`, [
      `Only the session named on each row is touched (${nSess} session${nSess > 1 ? 's' : ''}).`,
      ...(allRows ? [`${allRows} row(s) without QTY close ALL of their session's pending.`] : []),
      ...(qtyRows ? [`${qtyRows} row(s) with QTY cancel only that many pieces, oldest pending first (more than pending = the extra is ignored).`] : []),
      'Open BDC lines are cancelled only where nothing stays pending (in any session).',
    ])
    if (remarks === null) return

    setSubmitting('close'); setResult(null)
    try {
      const { data } = await pendAlcAPI.closeRows({
        reason: remarks,
        confirm_close_all_stores: wildcardRows.length > 0,
        rows: payloadRows(),
      })
      setResult(data)
      toast.success(
        `Cancelled ${n0(data.qty_cancelled)} pcs · ${data.pend_rows_closed} rows closed` +
        (data.pend_rows_cut ? ` · ${data.pend_rows_cut} cut` : '') +
        ` · ${data.history_rows_cancelled} BDC lines cancelled`
      )
      clearAll()
    } catch (e) {
      toast.error(errText(e, 'Adhoc close failed'))
    } finally {
      setSubmitting(false)
    }
  }

  const checkFile = async () => {
    if (!file) return
    setSubmitting('checkFile'); setResult(null)
    try {
      const { data } = await pendAlcAPI.closeRowsFile(file, globalReason.trim() || null, false, true)
      setResult({ ...data, file: file.name })
    } catch (e) {
      toast.error(errText(e, 'File check failed'))
    } finally {
      setSubmitting(false)
    }
  }

  // The file with SESSION_ID filled, as Excel (read only): fix it there, then upload it.
  const fillFile = async () => {
    if (!file) return
    setSubmitting('fillFile')
    try {
      const res = await pendAlcAPI.fillSessionsFile(file, globalReason.trim() || null)
      saveBlob(res, 'adhoc_close_sessions.xlsx')
      let s = null
      try { s = JSON.parse(res.headers?.['x-fill-summary'] || 'null') } catch { s = null }
      toast.success(s
        ? `Filled file downloaded: ${n0(s.rows_in)} row(s) → ${n0(s.rows_out)} with a session` +
          (s.nothing_pending ? ` · ${n0(s.nothing_pending)} with nothing pending (sheet "Nothing pending")` : '') +
          '. Check it, then choose it here and upload.'
        : 'Filled file downloaded — check it, then choose it here and upload.', { duration: 9000 })
    } catch (e) {
      toast.error(await blobErrText(e, 'Fill sessions failed'))
    } finally {
      setSubmitting(false)
    }
  }

  const submitFile = async () => {
    if (!file) return
    const count = fileRows?.length
    // Same blank-ST_CD consent as the row editor. fileRows is populated by
    // the CSV preview parser; when it's null (e.g. an .xlsx the browser
    // can't preview) we can't count wildcards up-front, so opt in and let
    // the backend's own guard + audit log be the record.
    const wildcardCount = fileRows
      ? fileRows.filter(r => !String(r.st_cd ?? '').trim()).length
      : null
    if (wildcardCount && !await confirmDialog({
      tone: 'danger',
      title: `${wildcardCount} row(s) in ${file.name} have a blank store code (ST_CD)`,
      body: "Those close the article across ALL stores of the SRC RDC in the row's session, not one store.",
      confirmLabel: 'Yes, all stores',
    })) return
    if (wildcardCount === null && !await confirmDialog({
      tone: 'warn',
      title: `Store codes in ${file.name} could not be previewed`,
      body: "Any row with a blank ST_CD will close the article across ALL stores of its SRC RDC in the row's session. Use Check file first to see every line.",
      confirmLabel: 'Continue',
    })) return
    const remarks = await askRemarks(
      count != null ? `Adhoc-close ${count} row(s) from ${file.name}?` : `Adhoc-close the rows in ${file.name}?`,
      ['Every row touches only the SESSION_ID on it.',
       'Rows with QTY cancel only that many pieces (oldest pending first, extra ignored).',
       "Rows without QTY close ALL of their session's pending.",
       "A row's own REASON is kept after the remarks."])
    if (remarks === null) return

    setSubmitting('file'); setResult(null)
    try {
      const { data } = await pendAlcAPI.closeRowsFile(
        file, remarks, wildcardCount !== 0
      )
      setResult({ ...data, file: file.name })
      toast.success(
        `Cancelled ${n0(data.qty_cancelled)} pcs · ${data.pend_rows_closed} rows closed` +
        (data.pend_rows_cut ? ` · ${data.pend_rows_cut} cut` : '') +
        ` · ${data.history_rows_cancelled} BDC lines cancelled`
      )
      setFile(null); setFileRows(null)
      if (fileRef.current) fileRef.current.value = ''
    } catch (e) {
      toast.error(errText(e, 'File upload failed'))
    } finally {
      setSubmitting(false)
    }
  }

  // Every close asks to confirm and for remarks (user, 2026-11-25) — the app's own dialog, never
  // the browser's confirm box. The remarks start from the box above; a row's REASON is kept after them.
  const askRemarks = (title, bullets) => promptDialog({
    tone: 'danger', title, bullets,
    input: { label: 'Remarks', multiline: true, rows: 2, defaultValue: globalReason.trim(),
             placeholder: 'Why these are closed — e.g. no MSA stock, bot mis-allocated',
             hint: "Saved on every closed / cut row (REMARKS) and in the Operations Log; a row's own REASON is added after it" },
    confirmLabel: 'Adhoc close',
    footnote: 'Revertable from Pending Allocation › Operations Log',
  })

  const btn = (enabled, bg) => ({
    fontSize: 10, padding: '4px 10px', border: 'none', background: enabled ? bg : C.textMuted,
    color: '#fff', borderRadius: 4, cursor: enabled ? 'pointer' : 'not-allowed',
    display: 'flex', alignItems: 'center', gap: 4, fontWeight: 600,
  })

  return (
    <div style={{ padding: '16px 20px', fontFamily: 'Inter,system-ui,sans-serif',
                  fontSize: 11, color: C.text, background: C.bg, minHeight: '100vh' }}>

      {/* Header */}
      <div style={{ display: 'flex', alignItems: 'center', gap: 10, marginBottom: 14 }}>
        <XCircle size={16} color={C.red}/>
        <div>
          <div style={{ fontSize: 13, fontWeight: 800 }}>Adhoc Close</div>
          <div style={{ fontSize: 10, color: C.textMuted }}>
            Close PEND_ALC rows + cancel their open BDC history.
            Use when a BDC line was generated but should not ship
            (e.g. no MSA stock). Every row names the SESSION it cancels from
            (Fill sessions fills it); optional QTY cancels only that many pieces
            (oldest pending first, more than pending = the extra is ignored).
          </div>
        </div>
      </div>

      {/* Global reason — applied to every row that doesn't carry its own */}
      <div style={{ background: C.card, border: `1px solid ${C.border}`, borderRadius: 8,
                    padding: 10, marginBottom: 10, display: 'flex', alignItems: 'center', gap: 8 }}>
        <span style={{ fontSize: 10, fontWeight: 600, color: C.textSub }}>Remarks (all rows — asked again when you close):</span>
        <input
          value={globalReason}
          onChange={e => setGlobalReason(e.target.value)}
          placeholder="e.g. No MSA stock — bot mis-allocated"
          style={{ flex: 1, fontSize: 11, padding: '5px 8px',
                   border: `1px solid ${C.border}`, borderRadius: 4 }}
        />
      </div>

      <datalist id="adhoc-close-sessions">
        {sessions.map(s => (
          <option key={s.session_id} value={s.session_id}>
            {`${s.source || ''} · ${fmtDate(s.approved_at)} · pending ${n0(s.pend_qty)}`}
          </option>
        ))}
      </datalist>

      <div style={{ display: 'grid', gridTemplateColumns: '2fr 1fr', gap: 12 }}>

        {/* Manual row entry */}
        <div style={{ background: C.card, border: `1px solid ${C.border}`, borderRadius: 8, overflow: 'hidden' }}>
          <div style={{ padding: '8px 12px', borderBottom: `1px solid ${C.border}`,
                        display: 'flex', alignItems: 'center', justifyContent: 'space-between' }}>
            <div style={{ fontSize: 10, fontWeight: 700, color: C.textSub, letterSpacing: '.05em' }}>
              ADHOC ENTRIES ({validRows.length} valid of {rows.length})
            </div>
            <div style={{ display: 'flex', gap: 6 }}>
              <button onClick={addRow}
                style={{ fontSize: 10, padding: '4px 8px', border: `1px solid ${C.border}`,
                         background: '#fff', color: C.primary, borderRadius: 4, cursor: 'pointer',
                         display: 'flex', alignItems: 'center', gap: 4 }}>
                <Plus size={11}/> Add row
              </button>
              <button onClick={clearAll} disabled={submitting}
                style={{ fontSize: 10, padding: '4px 8px', border: `1px solid ${C.border}`,
                         background: '#fff', color: C.textSub, borderRadius: 4, cursor: 'pointer' }}>
                Clear
              </button>
              <button onClick={fillRows} disabled={submitting || fillBlocked || !canClose}
                title={noClose || (noSession
                  ? `Turn the ${noSession} row(s) without a session into one row per session that has pending (QTY shared oldest session first) — nothing is closed`
                  : 'Every row has a session')}
                style={btn(!submitting && !fillBlocked && canClose, C.primary)}>
                <RefreshCw size={11}/> {submitting === 'fill' ? 'Filling…' : 'Fill sessions'}
              </button>
              <button onClick={checkRows} disabled={submitting || blocked || !canClose}
                title={noClose || 'Show what would close or be cut — nothing is changed'}
                style={btn(!submitting && !blocked && canClose, C.blue)}>
                <SearchCheck size={11}/> {submitting === 'check' ? 'Checking…' : 'Check'}
              </button>
              <button onClick={submitRows} disabled={submitting || blocked || !canClose}
                title={noClose}
                style={btn(!submitting && !blocked && canClose, C.red)}>
                <Send size={11}/> {submitting === 'close' ? 'Closing…' : 'Close rows'}
              </button>
            </div>
          </div>
          <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 10 }}>
            <thead><tr style={{ background: C.bg }}>
              <th style={th}>SRC RDC* <span style={sub}>(dispatch)</span></th>
              <th style={th}>ST_CD <span style={sub}>(blank = all stores)</span></th>
              <th style={th}>ARTICLE*</th>
              <th style={th}>SESSION* <span style={sub}>(required)</span></th>
              <th style={{ ...th, width: 90 }}>QTY <span style={sub}>(blank = all pending)</span></th>
              <th style={th}>REASON <span style={sub}>(added after the remarks)</span></th>
              <th style={{ ...th, width: 30 }}></th>
            </tr></thead>
            <tbody>
              {rows.map((r, i) => {
                const bad = badRow.has(i)
                const redInp = { ...inp, borderColor: C.red, background: '#fef2f2' }
                const qtyBad = bad && rowProblems(r).some(m => m !== NEED_SESSION)
                const qtyStyle = qtyBad ? redInp : inp
                const sessBad = bad && !r.session_id.trim()
                return (
                  <tr key={i} style={{ borderBottom: `1px solid ${C.border}`,
                                       background: i % 2 === 0 ? '#fff' : C.bg }}>
                    <td style={td}><input value={r.rdc} onChange={e => setRow(i, 'rdc', e.target.value)}
                      style={inp} placeholder="DH24"/></td>
                    <td style={td}><input value={r.st_cd} onChange={e => setRow(i, 'st_cd', e.target.value)}
                      style={qtyBad && !r.st_cd.trim() ? qtyStyle : inp} placeholder="(blank)"/></td>
                    <td style={td}><input value={r.article_number}
                      onChange={e => setRow(i, 'article_number', e.target.value)}
                      style={inp} placeholder="1110112278002"/></td>
                    <td style={td}><input value={r.session_id} list="adhoc-close-sessions"
                      onChange={e => setRow(i, 'session_id', e.target.value)}
                      style={sessBad ? redInp : inp} placeholder="pick a session"/>
                      {r.pending != null && (
                        <div style={{ fontSize: 9, color: C.textMuted, marginTop: 1 }}>
                          pending in this session {n0(r.pending)}
                        </div>
                      )}</td>
                    <td style={td}><input value={r.qty} inputMode="numeric"
                      onChange={e => setRow(i, 'qty', e.target.value)}
                      style={{ ...qtyStyle, textAlign: 'right' }} placeholder="(all)"/></td>
                    <td style={td}><input value={r.reason} onChange={e => setRow(i, 'reason', e.target.value)}
                      style={inp} placeholder="(remarks only)"/></td>
                    <td style={{ ...td, textAlign: 'center' }}>
                      {rows.length > 1 && (
                        <button onClick={() => removeRow(i)}
                          style={{ background: 'none', border: 'none', cursor: 'pointer',
                                   color: C.red, padding: 2 }}>
                          <Trash2 size={11}/>
                        </button>
                      )}
                    </td>
                  </tr>
                )
              })}
            </tbody>
          </table>
          {fillNote && (
            <div style={{ padding: '6px 12px', fontSize: 10, color: C.textSub, borderTop: `1px solid ${C.border}`, background: '#eef2ff' }}>
              Fill sessions: {n0(fillNote.filled)} row(s) filled — the table now has {n0(fillNote.out)} row(s), one per session
              with pending (oldest session first; a QTY is shared out in that order).
              {fillNote.extra > 0 && <> {n0(fillNote.extra)} pcs of QTY were more than the pending and were left out.</>}
              {fillNote.nothing.length > 0 && (
                <div style={{ color: C.amber, marginTop: 2 }}>
                  Taken out — nothing pending in any session: {fillNote.nothing.slice(0, 8)
                    .map(x => `row ${x.row} ${x.src_rdc}/${x.st_cd || 'all stores'}/${x.article_number}`).join(', ')}
                  {fillNote.nothing.length > 8 ? ` … +${fillNote.nothing.length - 8} more` : ''}
                </div>
              )}
            </div>
          )}
          {problems.length > 0 && (
            <div style={{ padding: '6px 12px', fontSize: 10, color: C.red, borderTop: `1px solid ${C.border}` }}>
              {noSession > 0 && !fillBlocked && (
                <div style={{ marginBottom: 2, fontWeight: 600 }}>
                  {noSession} row(s) have no session — press Fill sessions, or pick one in each row.
                </div>
              )}
              {problems.slice(0, 20).map(p => (
                <div key={p.i}><AlertTriangle size={9} style={{ verticalAlign: 'middle' }}/> Row {p.i + 1}: {p.list.join('; ')}</div>
              ))}
              {problems.length > 20 && <div>… +{problems.length - 20} more row(s)</div>}
            </div>
          )}
        </div>

        {/* File upload */}
        <div style={{ background: C.card, border: `1px solid ${C.border}`, borderRadius: 8, overflow: 'hidden' }}>
          <div style={{ padding: '8px 12px', borderBottom: `1px solid ${C.border}`,
                        display: 'flex', alignItems: 'center', justifyContent: 'space-between' }}>
            <div style={{ fontSize: 10, fontWeight: 700, color: C.textSub, letterSpacing: '.05em' }}>
              BULK UPLOAD
            </div>
            <button onClick={downloadTemplate}
              style={{ fontSize: 10, padding: '4px 8px', border: `1px solid ${C.border}`,
                       background: '#fff', color: C.primary, borderRadius: 4, cursor: 'pointer',
                       display: 'flex', alignItems: 'center', gap: 4 }}>
              <Download size={11}/> Template
            </button>
          </div>
          <div style={{ padding: 12, display: 'flex', flexDirection: 'column', gap: 8 }}>
            <div style={{ fontSize: 10, color: C.textSub }}>
              CSV or Excel with columns: <code style={code}>SRC_RDC (or RDC), ARTICLE_NUMBER, SESSION_ID</code><br/>
              Optional: <code style={code}>ST_CD, QTY, REASON</code><br/>
              <span style={{ color: C.textMuted }}>
                SESSION_ID on every row · blank QTY = all of that session's pending · QTY needs ST_CD.
                No sessions yet? <b>Fill sessions</b> gives the file back with one row per session that has pending.
              </span>
            </div>
            <input
              ref={fileRef}
              type="file"
              accept=".csv,.xlsx,.xls"
              disabled={!canClose} title={noClose}
              onChange={onPickFile}
              style={{ fontSize: 10 }}
            />
            {file && (
              <div style={{ background: C.bg, border: `1px solid ${C.border}`, borderRadius: 4,
                            padding: 8, fontSize: 10, display: 'flex', alignItems: 'center', gap: 6 }}>
                <FileText size={12} color={C.blue}/>
                <span style={{ flex: 1 }}>{file.name}</span>
                {fileRows != null && (
                  <span style={{ color: C.textMuted }}>{fileRows.length.toLocaleString()} rows</span>
                )}
              </div>
            )}
            {fileRows != null && fileRows.some(r => !r.session_id) && (
              <div style={{ fontSize: 10, color: C.red }}>
                <AlertTriangle size={9} style={{ verticalAlign: 'middle' }}/>{' '}
                {fileRows.filter(r => !r.session_id).length.toLocaleString()} row(s) without SESSION_ID —
                press Fill sessions, check the Excel it gives back, then choose that file and upload it.
              </div>
            )}
            <button onClick={fillFile} disabled={!file || submitting || !canClose}
              title={noClose || 'Get this file back as Excel with SESSION_ID filled: one row per session that has pending (QTY shared oldest session first) — nothing is closed'}
              style={{ ...btn(!!file && !submitting && canClose, C.primary), justifyContent: 'center', padding: '6px 10px' }}>
              <RefreshCw size={11}/> {submitting === 'fillFile' ? 'Filling…' : 'Fill sessions (download Excel)'}
            </button>
            <div style={{ display: 'flex', gap: 6 }}>
              <button onClick={checkFile} disabled={!file || submitting || !canClose}
                title={noClose || 'Show what the file would close or cut — nothing is changed'}
                style={{ ...btn(!!file && !submitting && canClose, C.blue), flex: 1, justifyContent: 'center', padding: '6px 10px' }}>
                <SearchCheck size={11}/> {submitting === 'checkFile' ? 'Checking…' : 'Check file'}
              </button>
              <button onClick={submitFile} disabled={!file || submitting || !canClose}
                title={noClose}
                style={{ ...btn(!!file && !submitting && canClose, C.red), flex: 1, justifyContent: 'center', padding: '6px 10px' }}>
                <Upload size={11}/> {submitting === 'file' ? 'Uploading…' : 'Submit file'}
              </button>
            </div>
            <div style={{ fontSize: 9, color: C.textMuted, marginTop: 4 }}>
              <AlertTriangle size={9} style={{ verticalAlign: 'middle' }}/> Adhoc closes are
              logged as <code>ADHOC_CLOSE</code> in the Operations Log and can be reverted
              from there until a downstream BDC/DO touches the same keys.
            </div>
          </div>
        </div>
      </div>

      {result && <ResultPanel result={result} onOpen={setDetail}/>}
      {detail && <DetailModal detail={detail} dryRun={!!result?.dry_run} onClose={() => setDetail(null)}/>}
    </div>
  )
}

/* What the close did (or, for Check, would do): totals, then one row per entry. */
function ResultPanel({ result, onOpen }) {
  const dry = !!result.dry_run
  const lines = result.lines || []
  const allRows = result.line_rows || []
  const tone = dry ? C.blue : C.green
  const open = (title, pick) => {
    const rows = allRows.filter(pick)
    if (rows.length) onOpen({ title, rows })
  }
  const lineCols = useMemo(() => {
    const link = (v, title, pick) => (Number(v) > 0
      ? <button className="text-indigo-700 hover:underline" onClick={() => open(title, pick)}><Fig v={v}/></button>
      : <span>0</span>)
    return [
      { key: 'row', label: 'Row', align: 'right', w: 50, tip: 'Row of your entry list or file' },
      { key: 'src_rdc', label: 'SRC RDC', w: 70 },
      { key: 'st_cd', label: 'ST_CD', w: 80, value: r => r.st_cd || '(all stores)' },
      { key: 'article_number', label: 'Article', w: 120 },
      { key: 'session_id', label: 'Session', w: 170 },
      { key: 'qty', label: 'QTY asked', align: 'right', w: 80, value: r => (r.qty == null ? '' : r.qty),
        render: r => (r.qty == null ? <span className="text-gray-500">All</span> : <Fig v={r.qty}/>),
        tip: 'Blank QTY = all pending' },
      { key: 'pending_now', label: 'Pending now', align: 'right', w: 90,
        tip: 'Open pending for this row before the close' },
      { key: 'cancel_qty', label: dry ? 'Will cancel' : 'Cancelled', align: 'right', w: 90,
        render: r => link(r.cancel_qty, `Row ${r.row} — pending rows taken`, x => x.row === r.row) },
      { key: 'extra_ignored', label: 'Extra ignored', align: 'right', w: 90,
        tip: 'QTY above the pending — not cancelled' },
      { key: 'rows_closed', label: 'Rows closed', align: 'right', w: 80,
        render: r => link(r.rows_closed, `Row ${r.row} — pending rows closed`, x => x.row === r.row && x.result === 'CLOSED') },
      { key: 'rows_cut', label: 'Rows cut', align: 'right', w: 70,
        tip: 'Rows that keep the rest of their pending',
        render: r => link(r.rows_cut, `Row ${r.row} — pending rows cut`, x => x.row === r.row && x.result === 'CUT') },
      { key: 'status', label: 'Result', w: 190, value: r => STATUS_LABEL[r.status] || r.status,
        render: r => <span style={{ color: STATUS_TONE[r.status] || C.text, fontWeight: 600 }}>{STATUS_LABEL[r.status] || r.status}</span> },
      { key: 'other_pending', label: 'Pending in other sessions', align: 'right', w: 100,
        tip: 'The same store + article\'s pending in other sessions — not touched by this row' },
      { key: 'other_sessions', label: 'Other sessions', w: 260, value: r => othersText(r.other_sessions),
        tip: 'Other sessions with pending for the same store + article, oldest first (session: pending)' },
      { key: 'reason', label: 'Reason', w: 200, value: r => r.reason || '' },
    ]
  }, [dry, allRows]) // eslint-disable-line react-hooks/exhaustive-deps
  const totals = (shown) => {
    const sum = k => shown.reduce((s, r) => s + (Number(r[k]) || 0), 0)
    return { pending_now: sum('pending_now'), cancel_qty: sum('cancel_qty'), extra_ignored: sum('extra_ignored'),
             rows_closed: sum('rows_closed'), rows_cut: sum('rows_cut'), other_pending: sum('other_pending') }
  }
  const notIn = lines.filter(l => l.status === 'NOT_IN_SESSION')
  const sess = result.sessions || []
  return (
    <div style={{ marginTop: 12, background: C.card, border: `1px solid ${tone}`, borderRadius: 8, padding: 12 }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 10, marginBottom: 8 }}>
        {dry ? <SearchCheck size={14} color={tone}/> : <RefreshCw size={14} color={tone}/>}
        <div style={{ flex: 1, fontSize: 10 }}>
          <div style={{ fontWeight: 700, color: tone }}>
            {dry
              ? `Check only — nothing changed yet${result.file ? ` (${result.file})` : ''}. Press ${result.file ? 'Submit file' : 'Close rows'} to apply.`
              : `Adhoc close applied · op_key ${result.op_key}${result.file ? ` · ${result.file}` : ''}`}
          </div>
          {sess.length > 0 && (
            <div style={{ color: C.textSub, marginTop: 2 }}>
              Session{sess.length > 1 ? 's' : ''}: {sess.slice(0, 6).join(', ')}{sess.length > 6 ? ` +${sess.length - 6} more` : ''}
            </div>
          )}
          {!dry && (
            <div style={{ color: C.textSub, marginTop: 2 }}>
              Revertable from <a href="/pend-alc/operations" style={{ color: C.primary }}>Operations Log</a>.
            </div>
          )}
        </div>
      </div>
      <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8, marginBottom: 10 }}>
        <Kpi label="Rows entered" value={n0(result.input_keys)}
             sub={result.lines_total !== result.input_keys ? `${n0(result.lines_total)} after joining repeats` : undefined}/>
        <Kpi label={dry ? 'Pcs to cancel' : 'Pcs cancelled'} value={n0(result.qty_cancelled)} tone="text-red-600"/>
        <Kpi label="Extra QTY ignored" value={n0(result.extra_ignored)} tone="text-amber-600"
             tip="QTY above what was pending — not cancelled"/>
        <Kpi label={dry ? 'Pending rows to close' : 'Pending rows closed'} value={n0(result.pend_rows_closed)}
             onClick={result.pend_rows_closed > 0 ? () => open(dry ? 'Pending rows that will close' : 'Pending rows closed', x => x.result === 'CLOSED') : undefined}/>
        <Kpi label={dry ? 'Pending rows to cut' : 'Pending rows cut'} value={n0(result.pend_rows_cut)}
             tip="Rows that keep the rest of their pending (their ALLOC_QTY is cut)"
             onClick={result.pend_rows_cut > 0 ? () => open(dry ? 'Pending rows that will be cut' : 'Pending rows cut', x => x.result === 'CUT') : undefined}/>
        <Kpi label={dry ? 'Open BDC lines to cancel' : 'Open BDC lines cancelled'} value={n0(result.history_rows_cancelled)}
             tip="Only where nothing stays pending for the store + article"/>
        <Kpi label="Rows not in this session" value={n0(result.lines_not_in_session)} tone="text-amber-600"
             tip="The session on the row has nothing pending for it, but other sessions do — check the session"
             onClick={notIn.length > 0 ? () => onOpen({ kind: 'lines', title: 'Rows whose session has nothing pending — other sessions do', rows: notIn }) : undefined}/>
        <Kpi label="Rows with nothing pending" value={n0(result.lines_nothing_pending)} tone="text-gray-500"/>
      </div>
      {result.lines_total > lines.length && (
        <div style={{ fontSize: 10, color: C.amber, marginBottom: 6 }}>
          Showing the first {n0(lines.length)} of {n0(result.lines_total)} rows.
        </div>
      )}
      <GhTable id="lines" prefsPrefix={PREFS} exportPage={PAGE} rows={lines} columns={lineCols}
        rowKey={r => r.row} totals={totals} maxHeight="50vh" emptyText="No rows"
        rowClass={r => (r.status === 'NOTHING_PENDING' ? 'opacity-60' : '')}
        toolbar={<span className="text-xs text-gray-500">
          {dry ? 'What each row would do' : 'What each row did'} — click a figure to see the pending rows (session, approved date).
        </span>}/>
    </div>
  )
}

/* The pending rows behind a figure — same table component and Display as the result table. */
function DetailModal({ detail, dryRun, onClose }) {
  useEffect(() => {
    const k = (e) => { if (e.key === 'Escape') onClose() }
    window.addEventListener('keydown', k)
    return () => window.removeEventListener('keydown', k)
  }, [onClose])
  if (detail.kind === 'lines') return <LinesModal detail={detail} onClose={onClose}/>
  const cols = [
    { key: 'row', label: 'Row', align: 'right', w: 50 },
    { key: 'session_id', label: 'Session', w: 170 },
    { key: 'approved_at', label: 'Approved (IST)', w: 140, nofilter: true,
      render: r => <span className="text-xs">{fmtDateTime(r.approved_at, { seconds: false, label: false })}</span> },
    { key: 'src_rdc', label: 'SRC RDC', w: 70 },
    { key: 'st_cd', label: 'ST_CD', w: 70 },
    { key: 'article_number', label: 'Article', w: 120 },
    { key: 'alloc_qty', label: 'Alloc qty', align: 'right', w: 80 },
    { key: 'do_qty', label: 'DO qty', align: 'right', w: 70 },
    { key: 'pending', label: 'Pending', align: 'right', w: 70 },
    { key: 'cancel', label: dryRun ? 'Will cancel' : 'Cancelled', align: 'right', w: 80 },
    { key: 'result', label: 'Result', w: 190,
      value: r => (r.result === 'CLOSED'
        ? (dryRun ? 'Will close' : 'Closed')
        : (dryRun ? 'Will be cut (rest stays)' : 'Cut (rest stays)')) },
    { key: 'pend_alc_id', label: 'Pending row ID', align: 'right', w: 90 },
  ]
  const totals = (shown) => ({
    pending: shown.reduce((s, r) => s + (r.pending || 0), 0),
    cancel:  shown.reduce((s, r) => s + (r.cancel || 0), 0),
  })
  return (
    <div style={{ position: 'fixed', inset: 0, background: 'rgba(15,23,42,.35)', zIndex: 50,
                  display: 'flex', alignItems: 'center', justifyContent: 'center', padding: 16 }}
         onMouseDown={e => { if (e.target === e.currentTarget) onClose() }}>
      <div style={{ background: '#fff', borderRadius: 8, width: 'min(1100px, 100%)', maxHeight: '90vh',
                    overflow: 'auto', padding: 12 }}>
        <div style={{ display: 'flex', alignItems: 'center', marginBottom: 8 }}>
          <div style={{ flex: 1, fontSize: 12, fontWeight: 700 }}>{detail.title}</div>
          <button onClick={onClose} style={{ background: 'none', border: 'none', cursor: 'pointer' }}><X size={14}/></button>
        </div>
        <GhTable id="lineRows" prefsPrefix={PREFS} exportPage={PAGE} displayFrom="lines" rows={detail.rows}
          columns={cols} rowKey={r => `${r.row}-${r.pend_alc_id}`} totals={totals} maxHeight="70vh"
          emptyText="No rows" defaultSort={{ key: 'approved_at', dir: 'asc' }}/>
      </div>
    </div>
  )
}

/* Rows whose session has nothing pending while other sessions do — which session to use instead.
   Escape is handled by DetailModal, which renders this. */
function LinesModal({ detail, onClose }) {
  const cols = [
    { key: 'row', label: 'Row', align: 'right', w: 50, tip: 'Row of your entry list or file' },
    { key: 'src_rdc', label: 'SRC RDC', w: 70 },
    { key: 'st_cd', label: 'ST_CD', w: 80, value: r => r.st_cd || '(all stores)' },
    { key: 'article_number', label: 'Article', w: 120 },
    { key: 'session_id', label: 'Session on the row', w: 170 },
    { key: 'qty', label: 'QTY asked', align: 'right', w: 80, value: r => (r.qty == null ? '' : r.qty),
      render: r => (r.qty == null ? <span className="text-gray-500">All</span> : <Fig v={r.qty}/>) },
    { key: 'other_pending', label: 'Pending in other sessions', align: 'right', w: 110 },
    { key: 'other_sessions', label: 'Other sessions (oldest first)', w: 320, value: r => othersText(r.other_sessions) },
  ]
  const totals = (shown) => ({ other_pending: shown.reduce((s, r) => s + (Number(r.other_pending) || 0), 0) })
  return (
    <div style={{ position: 'fixed', inset: 0, background: 'rgba(15,23,42,.35)', zIndex: 50,
                  display: 'flex', alignItems: 'center', justifyContent: 'center', padding: 16 }}
         onMouseDown={e => { if (e.target === e.currentTarget) onClose() }}>
      <div style={{ background: '#fff', borderRadius: 8, width: 'min(1100px, 100%)', maxHeight: '90vh',
                    overflow: 'auto', padding: 12 }}>
        <div style={{ display: 'flex', alignItems: 'center', marginBottom: 8 }}>
          <div style={{ flex: 1, fontSize: 12, fontWeight: 700 }}>{detail.title}</div>
          <button onClick={onClose} style={{ background: 'none', border: 'none', cursor: 'pointer' }}><X size={14}/></button>
        </div>
        <GhTable id="notInSession" prefsPrefix={PREFS} exportPage={PAGE} displayFrom="lines" rows={detail.rows}
          columns={cols} rowKey={r => r.row} totals={totals} maxHeight="70vh" emptyText="No rows"/>
      </div>
    </div>
  )
}

const th   = { padding: '6px 8px', textAlign: 'left', fontWeight: 700, color: C.textSub,
               fontSize: 9, letterSpacing: '.04em', borderBottom: `1px solid ${C.border}` }
const sub  = { color: C.textMuted, fontWeight: 400 }
const td   = { padding: '4px 6px' }
const inp  = { width: '100%', fontSize: 10, padding: '4px 6px',
               border: `1px solid ${C.border}`, borderRadius: 3 }
const code = { background: C.bg, padding: '0 4px', borderRadius: 3 }
