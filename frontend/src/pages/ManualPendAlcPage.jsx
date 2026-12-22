/**
 * ManualPendAlcPage — Manual Pending Allocation entry tool
 * Insert allocation rows directly into ARS_PEND_ALC (SOURCE='MANUAL').
 * The backend automatically adjusts ARS_MSA_TOTAL/GEN_ART/VAR_ART for the
 * affected (SRC_RDC, ARTICLE) keys: PEND_QTY goes up, FNL_Q goes down — same
 * for both manual entry and bulk CSV / Excel upload. SRC_RDC = the dispatch
 * warehouse (sent as `src_rdc`); the ledger's RDC (the store's own
 * warehouse) is filled by the backend from the store master by ST_CD.
 *
 * Checks (2026-11-19, backend app/services/manual_pend_check.py): before a row
 * is saved it must have
 *   - free stock at its SRC_RDC (MSA FNL_Q of its type) — FRESH / blank rows only;
 *     GRT rows are not stock-checked (user, 2026-11-23), and
 *   - MAJ_CAT need left at its store: ROUND(MBQ × Listing growth %) − STK_TTL
 *     from ARS_GRID_MJ (STK_TTL already holds the pending).
 * One row per SRC_RDC + store + article + type (2026-11-23): every copy of a key
 * that appears twice is refused as "Duplicate row" (correct it — not approvable).
 * Rows are taken in list order — a passing row uses up stock / need for the rows
 * after it. Check shows every row with the reason and figures; Submit saves only
 * the rows that pass (the server checks each batch again); "Download errors"
 * gives an Excel of the failed rows + why + suggested qty, for the team to
 * correct and upload again (columns are found by header, so it uploads as is).
 *
 * Suggested qty (2026-11-19): a row refused only for stock / MAJ_CAT need gets
 * the qty that still fits after every OK row (Result "Part fits"). "Use
 * suggested qty" puts those in (the asked qty is kept to show "revised from")
 * and checks again — they pass — then Submit saves as usual.
 *
 * Approve without correction (2026-11-20, user: "validate after upload; in case
 * of admin or rights then can approve without correction"): a file is checked as
 * soon as it is uploaded. Everyone corrects the error rows (Download errors / Use
 * suggested qty). An admin, or a user given the page action APPROVE, also gets
 * "Approve & Submit": the OK rows plus the rows that failed ONLY the stock /
 * MAJ_CAT need check are saved as they are (REMARKS "APPROVED BY <user> (...)").
 * Rows with a data error (store / article unknown, bad qty, ...) are never saved.
 *
 * Approval (2026-12-11, user: "would like to implement approval mechanism"; backend approvals connector
 * MANUAL_PEND): when Manual Entry has a row in Settings › Approvals, a user who is not an admin no longer
 * saves — the checked rows go as ONE request ("Send for approval": the OK rows; "Send incl. … over the check":
 * also the rows refused only by the stock / MAJ_CAT need check, for the approver to approve as they are).
 * Nothing reaches ARS_PEND_ALC until it is approved; each approver approves the MAJ_CATs of their data scope.
 * Tabs Approvals / My requests / Who approves (the shared request screens, components/approvals/ModuleRequests);
 * the request window adds "Check now" (the waiting rows against today's stock / need) and the rows as Excel.
 * No Manual Entry row in Settings › Approvals (or an admin) = saved at once, as before.
 *
 * Two modes:
 *   - manual: small ad-hoc entry (≤ BULK_THRESHOLD rows). Renders editable table.
 *   - bulk:   large CSV / Excel upload. Skips table render entirely, shows summary +
 *             head/tail preview. Required because rendering 200k <input>s
 *             freezes the browser.
 */
import { useState, useRef, useMemo, useEffect, useCallback } from 'react'
import { useSearchParams } from 'react-router-dom'
import * as XLSX from 'xlsx'
import { pendAlcAPI, approvalsAPI, saveBlob } from '@/services/api'
import useAuthStore from '@/store/authStore'
import { todayIst, istStamp } from '@/utils/istTime'
import toast from 'react-hot-toast'
import { confirmDialog } from '@/components/ui/ConfirmDialog'
import { GhTable, Kpi, Fig } from '@/components/reports/GhTable'
import { RequestsTab, RequestWindow } from '@/components/approvals/ModuleRequests'
import WhoApproves from '@/components/approvals/WhoApproves'
import {
  Upload, Plus, Trash2, Send, RefreshCw, CheckCircle, ClipboardList,
  Download, Database, X, FileText, SearchCheck, AlertTriangle, Wand2, ShieldCheck,
  Clock, Inbox, Users, ListChecks,
} from 'lucide-react'

const C = {
  primary: '#4f46e5', blue: '#0891b2', green: '#16a34a',
  amber: '#d97706', red: '#dc2626', text: '#1e293b',
  textSub: '#64748b', textMuted: '#94a3b8', border: '#e2e8f0',
  bg: '#f8fafc', card: '#ffffff',
}

const PAGE = 'PAGE_PEND_MANUAL_ENTRY'
const PREFS = 'pendManualEntry.table.'
const MODULE = 'MANUAL_PEND'          // Settings › Approvals module (backend approvals/connectors/manual_pend.py)
const approverText = (rt) => (rt?.APPROVERS || []).map(a => `${a.LABEL} (L${a.LEVEL})`).join(' or ')

// `rdc` in the row state = the DISPATCH warehouse (sent as `src_rdc`).
const EMPTY_ROW = {
  rdc: '', st_cd: '', article_number: '', alloc_qty: '',
  maj_cat: '', gen_art_number: '', clr: '', alloc_type: '', remarks: '',
}
const DATA_KEYS = Object.keys(EMPTY_ROW)

// Valid ALLOC_TYPE values. '' on a row = "use the page-level default".
// FA / CONS (central pending step 3, 2026-11-30): FA & CONS lines — checked against the FA & CONS Store Master
// and MBQ instead of MSA stock / MAJ_CAT grid; saved under session FACONS-<upload session>.
const ALLOC_TYPES = ['FRESH', 'GRT', 'FA', 'CONS']
const typeColor = (t) => (t === 'GRT' ? C.amber : (t === 'FA' || t === 'CONS') ? '#7c3aed' : C.green)

// Above this row count, switch to bulk mode (no table render).
const BULK_THRESHOLD = 100

// Network payload chunking — submit large bulk uploads in batches so the
// browser doesn't try to encode 30+ MB of JSON in one go and the user sees
// progress instead of a frozen tab.
const SUBMIT_CHUNK = 10000

const n0 = (v) => (v == null || v === '' ? '' : Math.round(Number(v) || 0).toLocaleString('en-IN'))

/* FastAPI `detail` may be an object ({detail, error_rows, lines}) — always a string for toast. */
function errText(e, fallback) {
  const d = e?.response?.data?.detail
  if (typeof d === 'string' && d.trim()) return d
  if (d && typeof d === 'object' && typeof d.detail === 'string') return d.detail
  if (typeof e?.message === 'string' && e.message) return e.message
  return fallback
}

const cellText = (v) => (v == null ? '' : typeof v === 'number' ? String(v) : String(v).trim())
const hasContent = (r) => DATA_KEYS.some(k => cellText(r[k]) !== '')

// Normalise a header: strip BOM, lowercase, spaces/dashes/dots → underscore, so
// "Gen Art Number", "gen-art-no", "gen.art_number" all match the synonym lists.
const normHead = h => cellText(h).toLowerCase()
  .replace(/^﻿/, '')
  .replace(/[\s\-.]+/g, '_')
  .replace(/_+/g, '_')

/* table = array of rows (array of cells), [0] = header. Returns null when a
 * required column is missing. Every row with any value is kept (an incomplete
 * row comes back from Check as an error, not silently dropped); `row` = the
 * row number in the file (header = 1). */
function parseTable(table) {
  if (!table?.length) return []
  const hdr = (table[0] || []).map(normHead)
  const idx = (...names) => hdr.findIndex(h => names.includes(h))
  // Dispatch warehouse — SRC_RDC (preferred) or the older RDC column. SRC_RDC
  // wins when a file carries both (RDC there would be the store's own WH).
  const srcIdx  = idx('src_rdc','srcrdc','dispatch_rdc','dispatch_wh')
  const rdcIdx  = srcIdx >= 0 ? srcIdx : idx('rdc','source_warehouse','source_wh','warehouse','wh')
  const stIdx   = idx('st_cd','st_code','store','store_code','dest_store','destination_store','werks')
  const artIdx  = idx('article_number','article','material_no','material','matnr','var_art')
  const qtyIdx  = idx('alloc_qty','allocation_qty','qty','quantity','alloc')
  const mcIdx   = idx('maj_cat','major_category','majcat')
  // gen_art_number / gen_art / gen_art_no / generic_article / etc. — the
  // backend column is GEN_ART_NUMBER but in user files we accept any of these.
  const ganIdx  = idx(
    'gen_art_number','gen_art','genart','gen_art_no','gen_art_id',
    'gen_article','gen_article_number','generic_article','generic_article_number'
  )
  const clrIdx  = idx('clr','colour','color')
  const atIdx   = idx('alloc_type','alloctype','allocation_type','type')
  const remIdx  = idx('remarks','remark','notes','note','comment')
  if (rdcIdx < 0 || artIdx < 0 || qtyIdx < 0) return null
  const out = []
  for (let i = 1; i < table.length; i++) {
    const cols = table[i] || []
    const get = (j) => (j >= 0 ? cellText(cols[j]) : '')
    const r = {
      row:            i + 1,
      rdc:            get(rdcIdx),
      st_cd:          get(stIdx),
      article_number: get(artIdx),
      alloc_qty:      get(qtyIdx),
      maj_cat:        get(mcIdx),
      gen_art_number: get(ganIdx),
      clr:            get(clrIdx),
      // FRESH / GRT kept upper-case; anything else is kept as typed so Check
      // flags it (before 2026-11-19 it silently became the page default).
      alloc_type:     get(atIdx).toUpperCase(),
      remarks:        get(remIdx),
    }
    if (hasContent(r)) out.push(r)
  }
  return out
}

const csvToTable = (text) => String(text || '').replace(/\r/g, '').split('\n').map(l => l.split(','))

function checkPayload(r) {
  return {
    row: r.row, src_rdc: cellText(r.rdc), st_cd: cellText(r.st_cd),
    article_number: cellText(r.article_number), alloc_qty: cellText(r.alloc_qty),
    maj_cat: cellText(r.maj_cat), gen_art_number: cellText(r.gen_art_number), clr: cellText(r.clr),
    alloc_type: cellText(r.alloc_type), remarks: cellText(r.remarks),
  }
}

function buildPayload(r, defaultAllocType) {
  // Row-level Alloc_Type wins; rows without one get the page-level default.
  const at = (r.alloc_type || '').trim().toUpperCase()
  const allocType = ALLOC_TYPES.includes(at) ? at : (defaultAllocType || '')
  return {
    row:            r.row,
    src_rdc:        r.rdc.trim(),          // dispatch warehouse
    rdc:            r.rdc.trim(),          // same value — older backends read `rdc`
    article_number: cellText(r.article_number),
    alloc_qty:      parseFloat(String(r.alloc_qty).replace(/,/g, '')),
    ...(r.st_cd?.trim()           ? { st_cd:          r.st_cd.trim() }          : {}),
    ...(r.maj_cat?.trim()          ? { maj_cat:        r.maj_cat.trim() }        : {}),
    ...(cellText(r.gen_art_number) ? { gen_art_number: cellText(r.gen_art_number) } : {}),
    ...(r.clr?.trim()              ? { clr:            r.clr.trim() }            : {}),
    ...(allocType                  ? { alloc_type:     allocType }               : {}),
    ...(r.remarks?.trim()          ? { remarks:        r.remarks.trim() }        : {}),
  }
}

const RESULT_LABEL = { OK: 'OK', REVISE: 'Part fits', ERROR: 'Error' }
// A refused row: an approver may save it as it is (failed only stock / MAJ_CAT need), or it has to be corrected.
const approveText = (l) => (l.status === 'OK' ? '' : l.can_approve ? 'Can approve as is' : 'Correct the row')

// access: export-open — the user's own entry rows that failed the check + why, to correct and upload again
function downloadErrors(check) {
  const bad = (check?.lines || []).filter(l => l.status !== 'OK')
  if (!bad.length) return
  // Column order = how the team reads a row: the row's keys, what was asked, what
  // fits and why, then the figures. The upload finds its columns by header name
  // (SRC_RDC, ST_CD, Article_Number, Alloc_Qty, MAJ_CAT, Alloc_Type, GEN_ART_NUMBER,
  // CLR, Remarks), so this file uploads again as it is; the other columns are ignored.
  const head = ['SRC_RDC', 'ST_CD', 'Article_Number', 'MAJ_CAT', 'Alloc_Type', 'Alloc_Qty', 'SUGGESTED_QTY',
                'RESULT', 'ERROR', 'SUGGESTION', 'APPROVER', 'FREE_STOCK_AT_SRC_RDC', 'MAJ_CAT_NEED_LEFT', 'MBQ', 'GROWTH_PCT',
                'MBQ_AFTER_GROWTH', 'STK_TTL_INCL_PENDING', 'GEN_ART_NUMBER', 'CLR', 'Remarks', 'ROW', 'MASTER_NOTE']
  const num = v => (v == null || v === '' ? '' : Number(v))
  const data = bad.map(l => [
    l.src_rdc, l.st_cd, l.article_number, l.maj_cat_in || l.maj_cat, l.alloc_type_in || l.alloc_type,
    l.alloc_qty, num(l.suggested_qty), RESULT_LABEL[l.result] || l.result, l.error_text, l.suggest_text, approveText(l),
    num(l.stock_before), num(l.need_before), num(l.mbq), num(l.growth_pct), num(l.mbq_grown), num(l.stk_ttl),
    l.gen_art_number, l.clr, l.remarks, l.row, l.note,
  ])
  const ws = XLSX.utils.aoa_to_sheet([head, ...data])
  ws['!cols'] = [8, 8, 16, 14, 10, 9, 11, 9, 70, 60, 16, 12, 12, 8, 8, 10, 12, 14, 8, 22, 6, 40].map(w => ({ wch: w }))
  ws['!autofilter'] = { ref: XLSX.utils.encode_range({ s: { r: 0, c: 0 }, e: { r: data.length, c: head.length - 1 } }) }
  const sum = XLSX.utils.aoa_to_sheet([
    ['Manual Entry check', ''],
    ['Checked at (IST)', istStamp(check.checked_at)],
    ['Rows checked', check.rows],
    ['OK rows', check.ok_rows],
    ['Error rows', check.error_rows],
    ['  of which part fits (SUGGESTED_QTY)', `${check.revise_rows || 0} rows — ${check.revise_qty || 0} of ${check.revise_qty_asked || 0} pcs fit`],
    ['  of which nothing fits / fix the row', check.fail_rows ?? check.error_rows],
    ['  of which an approver can save as is', `${check.approve_rows || 0} rows (${check.approve_qty || 0} pcs) — failed only the stock / MAJ_CAT need check`],
    ['  of which must be corrected', `${check.fix_rows ?? 0} rows — data error (store / article / qty / type)`],
    ['Growth % used', check.growth_pct],
    ['Growth % from', check.growth_source],
    ['Need rule', 'MAJ_CAT need = ROUND(MBQ × growth % ÷ 100) − STK_TTL (ARS_GRID_MJ; STK_TTL includes pending)'],
    ['Stock rule', 'Free stock = MSA FNL_Q at the SRC_RDC for the article and type (blank type = FRESH). GRT rows: stock not checked, MAJ_CAT need only.'],
    ['Duplicate rule', 'One row per SRC_RDC + ST_CD + Article + Alloc_Type. Every copy of a repeated key is refused — keep one row with the full qty.'],
    [],
    ['Reason', 'Rows'],
    ...(check.by_error || []).map(e => [e.text, e.rows]),
    [],
    ['Suggested qty', 'A row refused only for stock / MAJ_CAT need: the qty that still fits after every OK row of the list (OK rows keep their qty). 0 = nothing fits; blank = fix the row first.'],
    ['How to correct', 'Fix the rows on sheet Errors and upload this file again on Manual Entry (columns are found by their header, so the order does not matter). To take the suggestion, copy SUGGESTED_QTY into Alloc_Qty.'],
    ['Approve as is', 'APPROVER = "Can approve as is": an admin, or a user given "Approve without correction" on Manual Entry, may save the row as it is with Approve & Submit. "Correct the row": the data is wrong and has to be fixed.'],
  ])
  sum['!cols'] = [{ wch: 22 }, { wch: 100 }]
  const wb = XLSX.utils.book_new()
  XLSX.utils.book_append_sheet(wb, ws, 'Errors')
  XLSX.utils.book_append_sheet(wb, sum, 'Summary')
  const stamp = istStamp(check.checked_at).replace(/[-:]/g, '').replace(' ', '_').slice(0, 13)
  XLSX.writeFile(wb, `Manual_Entry_Errors_${stamp}.xlsx`)
}

export default function ManualPendAlcPage() {
  const can = useAuthStore(s => s.can)
  const canAdd = can(PAGE, 'CREATE')
  const roles = useAuthStore(s => s.roles) || []
  const admin = roles.includes('ADMIN') || roles.includes('SUPER_ADMIN')

  // Approvals (2026-12-11): tab + request window in the URL (the bell and the mails link here)
  const [params, setParams] = useSearchParams()
  const setQ = useCallback((patch) => {
    setParams(p => {
      const n = new URLSearchParams(p)
      Object.entries(patch).forEach(([k, v]) => (v ? n.set(k, v) : n.delete(k)))
      return n
    }, { replace: true })
  }, [setParams])
  const tabParam = params.get('tab')
  const tab = ['approve', 'mine', 'all', 'levels'].includes(tabParam) ? tabParam : 'entry'
  const reqId = Number(params.get('req')) || null
  const [appr, setAppr] = useState(null)              // {on, admin, direct_upload, may_approve, waiting_for_me, mine_open, mine_any}
  const [reloadKey, setReloadKey] = useState(0)
  const [note, setNote] = useState('')                // note for the approver (the request's remarks)
  const [reqResult, setReqResult] = useState(null)    // the last request sent from this page
  useEffect(() => {
    pendAlcAPI.manualApprovalState().then(r => setAppr(r.data)).catch(() => setAppr(null))
  }, [reloadKey])
  const onReqChanged = useCallback(() => setReloadKey(k => k + 1), [])
  // Manual mode rows live in state (small list, drives the editable table).
  const [rows, setRows]             = useState([{ ...EMPTY_ROW }])
  // Bulk mode rows live in a ref to avoid React re-rendering on huge arrays.
  const bulkRowsRef                 = useRef(null)
  const [bulkMode, setBulkMode]     = useState(false)
  const [bulkCount, setBulkCount]   = useState(0)
  const [bulkPreview, setBulkPreview] = useState([])  // first 5 rows for display
  const [fileName, setFileName]     = useState('')

  const [submitting, setSubmitting] = useState(false)
  const [checking, setChecking]     = useState(false)
  const [progress, setProgress]     = useState(null) // { sent, total }
  const [upload, setUpload]         = useState(null) // the last upload's batch list (2026-12-14)
  const uploadRef                   = useRef(null)   // its batches + rows, for Send the remaining batches
  // Last Check: the server's answer + the rows it was run on (by row number).
  const [check, setCheck]           = useState(null)
  const checkSrcRef                 = useRef(new Map())
  // Typed pend — applied to rows that don't carry their own Alloc_Type
  // (file column or per-row select). FRESH is the operational default.
  const [defaultAllocType, setDefaultAllocType] = useState('FRESH')
  const fileRef = useRef()

  // Warn before tab close / refresh while an upload is in flight. Browser
  // handles the rest — message text is no longer customisable in modern
  // browsers (security), but the prompt still appears.
  useEffect(() => {
    if (!submitting) return
    const onBeforeUnload = (e) => {
      e.preventDefault()
      e.returnValue = ''
    }
    window.addEventListener('beforeunload', onBeforeUnload)
    return () => window.removeEventListener('beforeunload', onBeforeUnload)
  }, [submitting])

  // Any change to the rows or the default type makes the last Check stale.
  const stale = () => setCheck(null)
  const setRow = (i, field, val) => {
    stale()
    setRows(prev => prev.map((r, idx) => idx === i ? { ...r, [field]: val } : r))
  }
  const addRow = () => { stale(); setRows(prev => [...prev, { ...EMPTY_ROW }]) }
  const removeRow = (i) => { stale(); setRows(prev => prev.filter((_, idx) => idx !== i)) }

  const loadRows = (parsed, name) => {
    stale(); setFileName(name || '')
    if (parsed.length > BULK_THRESHOLD) {
      bulkRowsRef.current = parsed
      setBulkMode(true)
      setBulkCount(parsed.length)
      setBulkPreview(parsed.slice(0, 5))
    } else {
      bulkRowsRef.current = null
      setBulkMode(false)
      setBulkCount(0)
      setBulkPreview([])
      setRows(parsed.length ? parsed : [{ ...EMPTY_ROW }])
    }
  }

  const exitBulkMode = () => { setUpload(null); uploadRef.current = null; loadRows([], '') }

  const handleFile = (e) => {
    const file = e.target.files?.[0]
    if (!file) return
    const isExcel = /\.(xlsx|xls)$/i.test(file.name)
    const reader = new FileReader()
    reader.onload = ev => {
      let table
      try {
        if (isExcel) {
          const wb = XLSX.read(ev.target.result, { type: 'array' })
          table = XLSX.utils.sheet_to_json(wb.Sheets[wb.SheetNames[0]], { header: 1, raw: true, defval: '' })
        } else {
          table = csvToTable(ev.target.result)
        }
      } catch (err) {
        toast.error(`Could not read ${file.name}: ${err?.message || err}`)
        return
      }
      const parsed = parseTable(table)
      if (!parsed) {
        toast.error('File must have columns: SRC_RDC (or RDC), Article_Number, Alloc_Qty (optional: ST_CD, MAJ_CAT, GEN_ART_NUMBER or GEN_ART, CLR, Alloc_Type [FRESH/GRT/FA/CONS], Remarks)')
        return
      }
      if (parsed.length === 0) {
        toast.error('No rows found in the file')
        return
      }
      setUpload(null)                // a new file: the last upload's list goes
      uploadRef.current = null
      loadRows(parsed, file.name)
      toast.success(parsed.length > BULK_THRESHOLD
        ? `Loaded ${parsed.length.toLocaleString()} rows in bulk mode — checking`
        : `Loaded ${parsed.length} rows — checking`)
      // Validate right after upload (user, 2026-11-20): the same rows sourceRows() gives —
      // file row numbers in bulk mode, entry-table positions otherwise.
      runCheck(parsed.length > BULK_THRESHOLD ? parsed : parsed.map((r, i) => ({ ...r, row: i + 1 })), file.name)
    }
    if (isExcel) reader.readAsArrayBuffer(file)
    else reader.readAsText(file)
    e.target.value = ''
  }

  // access: export-open — blank CSV template (headers + hard-coded sample rows, no data)
  const downloadSample = () => {
    const csv = '﻿'
      + 'SRC_RDC,ST_CD,Article_Number,Alloc_Qty,MAJ_CAT,GEN_ART_NUMBER,CLR,Alloc_Type,Remarks\n'
      + 'DW01,S001,1000000001,50,FOOTWEAR,90000001,RED,FRESH,Manual top-up\n'
      + 'DW01,S002,1000000001,30,FOOTWEAR,90000001,RED,GRT,Manual top-up\n'
      + 'DW02,S003,1000000002,120,APPAREL,90000002,BLUE,,\n'
    const blob = new Blob([csv], { type: 'text/csv;charset=utf-8' })
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = 'Manual_Alloc_Template.csv'
    document.body.appendChild(a)
    a.click()
    document.body.removeChild(a)
    setTimeout(() => URL.revokeObjectURL(url), 1000)
  }

  // The rows Check / Submit work on, each with its row number (file row in
  // bulk mode, position in the entry table otherwise).
  const sourceRows = () => {
    if (bulkMode) return (bulkRowsRef.current || []).filter(hasContent)
    return rows.map((r, i) => ({ ...r, row: i + 1 })).filter(hasContent)
  }

  const runCheck = async (srcOverride, nameOverride) => {
    const src = srcOverride || sourceRows()
    if (!src.length) {
      toast.error('Nothing to check — enter rows or choose a file')
      return null
    }
    setChecking(true)
    try {
      const { data } = await pendAlcAPI.manualCheck({
        rows: src.map(checkPayload),
        default_alloc_type: defaultAllocType || undefined,
      })
      checkSrcRef.current = new Map(src.map(r => [r.row, r]))
      // row → the qty first asked, for rows whose qty "Use suggested qty" changed
      const revisedFrom = Object.fromEntries(src
        .filter(r => r.asked_qty != null && cellText(r.asked_qty) !== cellText(r.alloc_qty))
        .map(r => [r.row, r.asked_qty]))
      const lines = (data.lines || []).map(l => (revisedFrom[l.row] != null ? { ...l, revised_from: revisedFrom[l.row] } : l))
      const res = { ...data, lines, revised_rows: Object.keys(revisedFrom).length, checked_at: Date.now(),
                    file: nameOverride ?? fileName }
      setCheck(res)
      if (res.error_rows) {
        toast.error(`${res.error_rows.toLocaleString()} of ${res.rows.toLocaleString()} row(s) failed the check`
          + (res.revise_rows ? ` — ${res.revise_rows.toLocaleString()} of them fit with a smaller qty (Use suggested qty)` : '')
          + (res.may_approve && res.approve_rows ? `. You may approve ${res.approve_rows.toLocaleString()} as they are (Approve & Submit)` : ''),
          { duration: 7000 })
      } else toast.success(`All ${res.rows.toLocaleString()} row(s) passed the check`)
      return res
    } catch (e) {
      toast.error(errText(e, 'Check failed'))
      return null
    } finally {
      setChecking(false)
    }
  }

  // Put the suggested qty into every "Part fits" row (the asked qty is kept to show
  // "revised from") and check again — those rows then pass, Submit saves as usual.
  const applySuggested = async () => {
    const sug = new Map((check?.suggested || []).map(([row, q]) => [row, q]))
    if (!sug.size) return
    const fix = (r) => {
      const q = sug.get(r.row)
      if (q == null) return r
      return { ...r, alloc_qty: String(q), asked_qty: r.asked_qty ?? r.alloc_qty }
    }
    let src
    if (bulkMode) {
      bulkRowsRef.current = (bulkRowsRef.current || []).map(fix)
      setBulkPreview(bulkRowsRef.current.slice(0, 5))
      src = bulkRowsRef.current.filter(hasContent)
    } else {
      const next = rows.map((r, i) => fix({ ...r, row: i + 1 }))
      setRows(next.map(({ row, ...r }) => r))   // eslint-disable-line no-unused-vars
      src = next.filter(hasContent)
    }
    toast.success(`Suggested qty put in ${sug.size.toLocaleString()} row(s) — checking again`)
    await runCheck(src)
  }

  // approve = Approve & Submit (admin / APPROVE right): the OK rows plus the rows that failed only
  // the stock / MAJ_CAT need check, saved as they are. The server checks the right and every row again.
  const handleSubmit = async (approve = false) => {
    // Always on a fresh Check of exactly these rows.
    const res = check || await runCheck()
    if (!res) return
    // Every OK row number comes back (the shown lines are capped for big files).
    const okSet = new Set(res.ok_row_numbers || (res.lines || []).filter(l => l.status === 'OK').map(l => l.row))
    const apSet = new Set(approve
      ? (res.approve_row_numbers || (res.lines || []).filter(l => l.can_approve).map(l => l.row)) : [])
    if (approve) {
      if (!res.may_approve) {
        toast.error('Only an admin, or a user given "Approve without correction" on Manual Entry, may approve rows as they are')
        return
      }
      if (!apSet.size && !okSet.size) {
        toast.error('No row can be saved — every row has a data error to correct. Use "Download errors".')
        return
      }
      // App dialog, never the browser's confirm(): the app's browser pane can refuse native
      // dialogs, and then the click would do nothing.
      if (!await confirmDialog({
        tone: 'warn',
        title: `Approve & Submit ${(okSet.size + apSet.size).toLocaleString()} row(s)?`,
        subtitle: `${n0((res.ok_qty || 0) + (res.approve_qty || 0))} pcs`,
        bullets: [
          ...(okSet.size > 0 ? [`${okSet.size.toLocaleString()} OK row(s) (${n0(res.ok_qty)} pcs)`] : []),
          `${apSet.size.toLocaleString()} row(s) saved WITHOUT correction, over the free stock / MAJ_CAT need `
            + `(${n0(res.approve_qty)} pcs, remarks "APPROVED BY you")`,
          ...(res.fix_rows > 0
            ? [`${res.fix_rows.toLocaleString()} row(s) with a data error are NOT saved — they have to be corrected`]
            : []),
        ],
        confirmLabel: 'Approve & Submit',
      })) return
    } else {
      if (!okSet.size) {
        toast.error('No row passed the check — nothing to submit. Use "Download errors" to correct them'
          + (res.may_approve && res.approve_rows ? ', or Approve & Submit to save them as they are.' : '.'))
        return
      }
      if (res.error_rows > 0 && !await confirmDialog({
        tone: 'warn',
        title: `Submit only the ${okSet.size.toLocaleString()} OK row(s)?`,
        subtitle: `${n0(res.ok_qty)} pcs`,
        body: `${res.error_rows.toLocaleString()} row(s) failed the check and will NOT be saved.`,
        bullets: [
          ...(res.revise_rows > 0
            ? [`${res.revise_rows.toLocaleString()} of them fit with a smaller qty (${n0(res.revise_qty)} of `
               + `${n0(res.revise_qty_asked)} pcs) — press Cancel, then "Use suggested qty" to save those too`]
            : []),
          ...(res.may_approve && res.approve_rows > 0
            ? [`You may also save ${res.approve_rows.toLocaleString()} of them as they are — press Cancel, then "Approve & Submit"`]
            : []),
          'Use "Download errors" to send the failed rows for correction',
        ],
        confirmLabel: 'Submit OK rows',
      })) return
    }
    const byNo = checkSrcRef.current
    const valid = [...byNo.values()].filter(r => okSet.has(r.row) || apSet.has(r.row))

    // Same file sent twice? (2026-12-14) Lines equal to an open manual line saved today in another upload.
    let allowDup = false
    const dup = res.duplicates
    if (dup?.rows > 0) {
      if (!await confirmDialog({
        tone: 'warn',
        title: `${dup.rows.toLocaleString()} line(s) were already saved today`,
        body: 'Same store, article, qty and type as an open manual line saved today in another upload. '
          + 'Is this the same file sent again?',
        bullets: [
          `Saved before in: ${dup.sessions.slice(0, 4).join(', ')}${dup.sessions.length > 4 ? ' …' : ''}`,
          ...dup.lines.slice(0, 5).map(l =>
            `Row ${l.row ?? '-'}: ${l.st_cd} · ${l.article_number} · ${n0(l.alloc_qty)} pcs · ${l.alloc_type}`),
          'Cancel = nothing is sent. "Upload again anyway" saves these lines a second time.',
        ],
        confirmLabel: 'Upload again anyway',
      })) return
      allowDup = true
    }
    // Many lines for one store (2026-12-14, Business Rule MANUAL_BIG_STORE_LINES): ask before sending.
    const bigAt = Number(res.big_store_lines) || 0
    if (bigAt > 0) {
      const per = new Map()
      for (const r of valid) {
        const st = cellText(r.st_cd).toUpperCase()
        const x = per.get(st) || { lines: 0, qty: 0 }
        x.lines += 1
        x.qty += Number(String(r.alloc_qty).replace(/,/g, '')) || 0
        per.set(st, x)
      }
      const big = [...per.entries()].filter(([, x]) => x.lines >= bigAt).sort((a, b) => b[1].lines - a[1].lines)
      if (big.length && !await confirmDialog({
        tone: 'warn',
        title: big.length === 1
          ? `${big[0][1].lines.toLocaleString()} lines for 1 store (${big[0][0]}), ${n0(big[0][1].qty)} qty: is this a store-opening fill?`
          : `${big.length} stores have ${bigAt.toLocaleString()} or more lines each: store-opening fills?`,
        body: `A usual manual upload has fewer than ${bigAt.toLocaleString()} lines for one store.`,
        bullets: big.slice(0, 8).map(([st, x]) => `${st}: ${x.lines.toLocaleString()} lines, ${n0(x.qty)} pcs`),
        confirmLabel: 'Yes, send',
      })) return
    }

    // ONE session for the whole upload; each batch carries its number (batch_no), so the server never saves a
    // batch twice and, after an error, only the batches not saved go again ("Send the remaining batches").
    const dateStr = todayIst().replace(/-/g, '')
    const up = {
      sessionId: `MANUAL-${dateStr}-${Math.random().toString(16).slice(2, 8)}`,
      approve, allowDup, defaultAllocType, total: valid.length, batches: [], adjustPending: [],
      checkErrRows: [...byNo.values()].filter(r => !okSet.has(r.row) && !apSet.has(r.row)),
      errorRows: res.error_rows - apSet.size,
      check: { ...res, submitted: true, approved: apSet.size },
    }
    up.check.session_id = up.sessionId
    for (let i = 0, no = 1; i < valid.length; i += SUBMIT_CHUNK, no++) {
      const src = valid.slice(i, i + SUBMIT_CHUNK)
      up.batches.push({
        no, from: i + 1, to: i + src.length, src, status: 'waiting', inserted: 0, approved: 0,
        qty: src.reduce((s, r) => s + (Number(String(r.alloc_qty).replace(/,/g, '')) || 0), 0),
        error: '', lines: [], adjusted: null,
      })
    }
    uploadRef.current = up
    await sendBatches(up)
  }

  // Send the batches still to go (waiting / not sent), one after another; then ask the server what it holds, so a
  // batch whose reply was lost shows Saved or Not sent — never "failed" while its rows are saved (2026-12-14).
  const sendBatches = async (up) => {
    const todo = up.batches.filter(b => b.status === 'waiting' || b.status === 'not_sent')
    if (!todo.length) return
    setSubmitting(true)
    const show = () => setUpload({ ...up, batches: up.batches.map(b => ({ ...b })) })
    let stop = ''
    try {
      for (let k = 0; k < todo.length; k++) {
        const b = todo[k]
        if (stop) { b.status = 'not_sent'; b.error = stop; continue }
        b.status = 'sending'
        b.error = ''
        show()
        setProgress({ batch: b.no, batches: up.batches.length, sent: b.from - 1, total: up.total })
        const payload = {
          rows: b.src.map(r => buildPayload(r, up.defaultAllocType)),
          session_id:      up.sessionId,
          batch_no:        b.no,
          batch_count:     up.batches.length,
          is_first_chunk:  b.no === 1,
          is_last_chunk:   k === todo.length - 1,
          // Backend-side safety net — fills any row that still lacks a type.
          default_alloc_type: up.defaultAllocType || undefined,
          ...(up.approve ? { approve: true } : {}),
          ...(up.allowDup ? { allow_duplicate: true } : {}),
        }
        for (let tries = 0; tries < 2; tries++) {
          try {
            const { data } = await pendAlcAPI.manualUpload(payload)
            Object.assign(b, { status: 'saved', inserted: data.inserted_rows || 0, approved: data.approved_rows || 0,
                               adjusted: data.adjusted || null, already: !!data.already_saved })
            break
          } catch (e) {
            const code = e?.response?.status
            const d = e?.response?.data?.detail
            if (code === 409 && d?.duplicate && !up.allowDup && tries === 0) {
              const again = await confirmDialog({
                tone: 'warn',
                title: `Batch ${b.no}: ${d.duplicate.rows.toLocaleString()} line(s) were already saved today`,
                body: 'Same store, article, qty and type as an open manual line saved today in another upload.',
                bullets: d.duplicate.lines.slice(0, 5).map(l =>
                  `Row ${l.row ?? '-'}: ${l.st_cd} · ${l.article_number} · ${n0(l.alloc_qty)} pcs (${l.session_id})`),
                confirmLabel: 'Upload again anyway',
              })
              if (again) { up.allowDup = true; payload.allow_duplicate = true; continue }
              Object.assign(b, { status: 'not_sent', error: 'Not sent: the same lines were already saved today' })
              stop = 'Not sent: the upload stopped at a batch already saved today'
            } else if (code === 409 && (d?.busy || d?.approval)) {
              Object.assign(b, { status: 'not_sent', error: errText(e, 'Not sent') })
              stop = d?.busy ? 'Not sent: another manual upload is in progress' : 'Not sent: Manual Entry goes through approval now'
              if (d?.approval) onReqChanged()
            } else if (code && code < 500) {
              // Refused whole (stock / need moved since Check, a data error, no right): nothing of it was saved
              Object.assign(b, { status: 'refused', error: errText(e, 'refused'), lines: d?.lines || [] })
            } else {
              // 5xx / time-out / no reply: saved or not — the server's batch record says so below
              Object.assign(b, { status: 'unknown', error: errText(e, 'no reply') })
            }
            break
          }
        }
        show()
        setProgress({ batch: b.no, batches: up.batches.length, sent: b.to, total: up.total })
      }
    } finally {
      await pendAlcAPI.manualUploadDone(up.sessionId).catch(() => {})   // let the next upload in
    }
    await readUploadState(up)
    finishUpload(up)
    setSubmitting(false)
    setProgress(null)
  }

  // The server's record of the session: batches saved, rows, batches whose MSA / Grid adjustment skipped a table.
  const readUploadState = async (up) => {
    try {
      const { data } = await pendAlcAPI.manualUploadState(up.sessionId)
      const saved = new Set(data.saved_batches || [])
      for (const b of up.batches) {
        if (b.status === 'unknown') {
          if (saved.has(b.no)) Object.assign(b, { status: 'saved', lostReply: true })
          else Object.assign(b, { status: 'not_sent', error: `Not saved (${b.error})` })
        }
      }
      up.adjustPending = data.adjust_pending || []
      up.server = { rows: data.rows, qty: data.qty }
    } catch (e) {
      up.stateError = errText(e, 'could not read the upload state')
    }
  }

  // After a send: only the rows NOT saved stay on the page (check errors + refused / not sent batches), the Check
  // stays on screen so its error lines can still be downloaded, and the batch list shows each batch's state.
  const finishUpload = (up) => {
    const by = (s) => up.batches.filter(b => b.status === s)
    const savedRows = by('saved').reduce((s, b) => s + b.inserted, 0)
    const left = [...up.checkErrRows, ...by('refused').flatMap(b => b.src), ...by('not_sent').flatMap(b => b.src)]
    loadRows(left.map(({ row, ...r }) => (left.length > BULK_THRESHOLD ? { ...r, row } : r)), fileName)
    setCheck(up.check)
    setUpload({ ...up, batches: up.batches.map(b => ({ ...b })) })
    const notSaved = by('refused').length + by('not_sent').length
    if (!notSaved) {
      toast.success(`Manual allocation submitted — ${savedRows.toLocaleString()} rows inserted (session ${up.sessionId})`)
    } else {
      toast.error(`${by('saved').length} of ${up.batches.length} batch(es) saved (${savedRows.toLocaleString()} rows). `
        + `${notSaved} not saved — see the batch list below.`, { duration: 10000 })
    }
  }

  const resumeUpload = async () => {
    const up = uploadRef.current
    if (!up || busy) return
    await sendBatches(up)
  }

  const reapplyAdjust = async () => {
    const up = uploadRef.current
    if (!up || busy) return
    if (!await confirmDialog({
      tone: 'warn',
      title: 'Re-apply the MSA / Grid adjustment?',
      body: 'Re-seeds MSA PEND_QTY / FNL_Q and every grid\'s PEND_ALC from the open pending lines (the same '
        + 're-sync a revert runs). It takes a few minutes and is safe to press twice.',
      confirmLabel: 'Re-apply',
    })) return
    setSubmitting(true)
    try {
      const { data } = await pendAlcAPI.manualUploadReapply(up.sessionId)
      if (data.ok) toast.success('MSA and grids re-seeded from the open pending lines')
      else toast.error(`Re-apply did not finish: ${data.msa?.error || data.grid?.error || 'see the server log'}`)
      await readUploadState(up)
      if (data.ok) up.batches.forEach(b => { if (b.adjusted && !b.adjusted.ok) b.adjusted = { ...b.adjusted, ok: true, reapplied: true } })
      setUpload({ ...up, batches: up.batches.map(b => ({ ...b })) })
    } catch (e) {
      toast.error(errText(e, 'Re-apply failed'))
    } finally {
      setSubmitting(false)
    }
  }

  // Approval on (Settings › Approvals has a Manual Entry row) and not an admin: the checked rows go as ONE request
  // on the approval engine — the OK rows, plus (includeOver) the rows refused only by the stock / MAJ_CAT need
  // check, for the approver to approve as they are. Nothing is saved to pending until it is approved (or at once
  // when the route says so: the set's top-level approver, a No approval row). The server checks every row again.
  const sendForApproval = async (includeOver = false) => {
    const res = check || await runCheck()
    if (!res) return
    const ap = res.approval || {}
    if (!ap.on || ap.direct_upload) { handleSubmit(includeOver); return }   // approval switched off meanwhile
    const rt = includeOver ? ap.all : ap.ok
    const okSet = new Set(res.ok_row_numbers || (res.lines || []).filter(l => l.status === 'OK').map(l => l.row))
    const apSet = new Set(includeOver
      ? (res.approve_row_numbers || (res.lines || []).filter(l => l.can_approve).map(l => l.row)) : [])
    if (!okSet.size && !apSet.size) {
      toast.error('No row passed the check — nothing to send. Correct them ("Download errors")'
        + (res.approve_rows ? ', or "Send incl. over the check" for the approver to approve them as they are.' : '.'))
      return
    }
    if (!rt || rt.ERROR) {
      toast.error(rt?.ERROR || 'Could not work out who approves — press Check again', { duration: 9000 })
      return
    }
    const n = okSet.size + apSet.size
    const qty = (res.ok_qty || 0) + (includeOver ? (res.approve_qty || 0) : 0)
    const left = res.error_rows - apSet.size
    if (!await confirmDialog({
      tone: includeOver ? 'warn' : undefined,
      title: rt.DIRECT ? `Submit ${n.toLocaleString()} row(s)? No approval needed` : `Send ${n.toLocaleString()} row(s) for approval?`,
      subtitle: `${n0(qty)} pcs`,
      bullets: [
        ...(okSet.size ? [`${okSet.size.toLocaleString()} row(s) that pass the check (${n0(res.ok_qty)} pcs)`] : []),
        ...(apSet.size ? [`${apSet.size.toLocaleString()} row(s) OVER the free stock / MAJ_CAT need (${n0(res.approve_qty)} pcs) — `
          + 'the approver approves them as they are'] : []),
        ...(left > 0 ? [`${left.toLocaleString()} row(s) with errors are NOT sent — they stay on the page for correction`] : []),
        rt.DIRECT
          ? `Saved to pending at once — ${String(rt.NOTE || `made by ${rt.DIRECT}`).replace(/^no approval needed — /, '')}`
          : `Waits for ${approverText(rt) || rt.WAITING || 'the approvers'}${rt.ENGINE_NAME ? ` (${rt.ENGINE_NAME})` : ''} — nothing is saved to pending until it is approved`,
      ],
      confirmLabel: rt.DIRECT ? 'Submit' : 'Send for approval',
    })) return
    const byNo = checkSrcRef.current
    const valid = [...byNo.values()].filter(r => okSet.has(r.row) || apSet.has(r.row))
    setSubmitting(true)
    setUpload(null)
    setReqResult(null)
    try {
      const { data } = await approvalsAPI.rSubmit(MODULE, { payload: {
        rows: valid.map(r => buildPayload(r, defaultAllocType)),
        include_over: includeOver,
        default_alloc_type: defaultAllocType || undefined,
        remarks: note.trim(),
        source: fileName ? 'UPLOAD' : 'PAGE',
        file_name: fileName || undefined,
      } })
      const d = data?.data || {}
      setReqResult({ id: d.REQ_ID, status: d.STATUS, message: data?.message, rows: valid.length, error_rows: left,
                     direct: !!d.applied })
      toast.success(data?.message || `REQ-${d.REQ_ID} sent`, { duration: 8000 })
      // Leave only the rows not sent on the page (for correction); the check stays, marked sent.
      const errRows = [...byNo.values()].filter(r => !okSet.has(r.row) && !apSet.has(r.row))
      loadRows(errRows.map(({ row, ...r }) => (bulkMode ? { ...r, row } : r)), fileName)
      setCheck({ ...res, submitted: true, request: d.REQ_ID, sent_rows: valid.length, sent_direct: !!d.applied })
      setNote('')
      onReqChanged()
    } catch (e) {
      const rowsTxt = (e?.response?.data?.errors || []).slice(0, 3).map(r => `${r.where}: ${r.error}`).join('; ')
      toast.error(errText(e, 'Not sent') + (rowsTxt ? ` — ${rowsTxt}` : ''), { duration: 10000 })
      setCheck(null)          // stock / need moved, or the settings — check again
    } finally {
      setSubmitting(false)
    }
  }

  const _inp = {
    fontSize: 10, padding: '4px 7px', border: `1px solid ${C.border}`,
    borderRadius: 4, width: '100%', outline: 'none',
  }

  const submittable = useMemo(() => {
    if (bulkMode) return bulkCount > 0
    return rows.some(hasContent)
  }, [bulkMode, bulkCount, rows])

  // Row position → its line in the last Check (manual mode only, not after Submit).
  const lineByPos = useMemo(() => {
    if (!check || check.submitted || bulkMode) return new Map()
    return new Map((check.lines || []).map(l => [l.row, l]))
  }, [check, bulkMode])

  const busy = submitting || checking

  // Approval mode: the last Check's word (fresh), else the page state. Admins and "no Manual Entry row in
  // Settings › Approvals" keep Submit / Approve & Submit as before.
  const live = check && !check.submitted ? check.approval : null
  const reqMode = !!(live ? (live.on && !live.direct_upload) : (appr?.on && !appr?.direct_upload))
  const apOk = live?.ok || null       // route of the OK rows
  const apAll = live?.all || null     // route of the OK rows + the rows over the check
  const showTabs = !!(appr && (appr.on || appr.waiting_for_me || appr.mine_any)) || tab !== 'entry'
  const mayApprove = !!(appr?.may_approve || admin)
  const tabs = [
    { k: 'entry', label: 'Entry', icon: ClipboardList },
    ...(mayApprove || appr?.waiting_for_me ? [{ k: 'approve', label: 'Approvals', icon: Inbox, n: appr?.waiting_for_me }] : []),
    { k: 'mine', label: 'My requests', icon: Clock, n: appr?.mine_open },
    ...(mayApprove ? [{ k: 'all', label: 'All requests', icon: ListChecks }] : []),
    { k: 'levels', label: 'Who approves', icon: Users },
  ]

  return (
    <div style={{ padding: '16px 20px', fontFamily: 'Inter,system-ui,sans-serif',
                  fontSize: 11, color: C.text, background: C.bg, minHeight: '100vh' }}>

      {/* Header */}
      <div style={{ display: 'flex', alignItems: 'center', gap: 10, marginBottom: 14, flexWrap: 'wrap' }}>
        <ClipboardList size={16} color={C.primary}/>
        <div style={{ fontSize: 13, fontWeight: 800, color: C.text }}>Manual Allocation Entry</div>
        <div style={{ fontSize: 10, color: C.textMuted }}>
          Insert allocation rows directly into ARS_PEND_ALC (SOURCE=MANUAL). Each row is checked first:
          free stock at the SRC RDC (MSA — not for GRT rows) and the store's MAJ_CAT need (MBQ × Listing growth % − stock incl. pending).
          FA / CONS rows (FA &amp; CONS lines) instead: store ACTIVE 1 on the FA &amp; CONS Store Master, article DIV FA / CO, its ref article planned in the FA &amp; CONS MBQ.
          One row per SRC RDC + store + article + type — duplicate rows are refused.
          {appr?.on && (appr.direct_upload
            ? ' Approval is on for Manual Entry — as an admin you save directly.'
            : ' Approval is on: the checked rows go to an approver; nothing is saved until it is approved.')}
        </div>
      </div>

      {showTabs && (
        <div style={{ display: 'flex', gap: 2, borderBottom: `1px solid ${C.border}`, marginBottom: 12 }}>
          {tabs.map(t => (
            <button key={t.k} onClick={() => setQ({ tab: t.k === 'entry' ? '' : t.k })}
              style={{ display: 'flex', alignItems: 'center', gap: 5, fontSize: 11, padding: '6px 12px',
                       marginBottom: -1, background: 'none', border: 'none', cursor: 'pointer',
                       borderBottom: `2px solid ${tab === t.k ? C.primary : 'transparent'}`,
                       color: tab === t.k ? C.primary : C.textSub, fontWeight: tab === t.k ? 700 : 500 }}>
              <t.icon size={13}/> {t.label}
              {t.n > 0 && (
                <span style={{ fontSize: 9, padding: '0 5px', borderRadius: 4, background: '#fef3c7', color: '#92400e' }}>{t.n}</span>
              )}
            </button>
          ))}
        </div>
      )}

      {(tab === 'approve' || tab === 'mine' || tab === 'all') && (
        <RequestsTab module={MODULE} page={PAGE} prefsPrefix={PREFS} box={tab}
          openReq={id => setQ({ req: String(id) })} reloadKey={reloadKey}/>
      )}
      {tab === 'levels' && (
        <WhoApproves load={() => approvalsAPI.rLevels(MODULE)} module={MODULE} scopeWord="type" page={PAGE} prefsPrefix={PREFS}
          csvName="manual_entry_who_approves" canSettings={admin || can('APPROVALS', 'VIEW')}
          rightText={<>Approvers need the <b>Approve without correction</b> right on Manual Entry (admins always have it) and a data scope
            over the request's MAJ_CATs; someone whose scope holds only some MAJ_CATs approves those, and their rows are saved to
            pending as soon as nothing more is needed for them. Rows over the free stock / MAJ_CAT need are saved as they are, with
            the request number in REMARKS.</>}/>
      )}
      {reqId && (
        <RequestWindow module={MODULE} page={PAGE} prefsPrefix={PREFS} id={reqId} canApprove={mayApprove}
          onClose={() => setQ({ req: '' })} onChanged={onReqChanged}
          extra={(d) => <ManualReqBox d={d} canRows={canAdd || mayApprove}/>}/>
      )}

      {tab === 'entry' && (<>
      {/* Upload file */}
      <div style={{ background: C.card, border: `1px solid ${C.border}`, borderRadius: 8,
                    padding: 12, marginBottom: 12 }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 10, marginBottom: 8, flexWrap: 'wrap' }}>
          <div style={{ fontSize: 10, fontWeight: 700, color: C.textSub, letterSpacing: '.05em' }}>
            IMPORT FROM CSV / EXCEL
          </div>
          <div style={{ fontSize: 9, color: C.textMuted }}>
            Required: SRC_RDC (dispatch WH; RDC also accepted), ST_CD, Article_Number, Alloc_Qty — optional: MAJ_CAT, GEN_ART_NUMBER (or GEN_ART), CLR, Alloc_Type (FRESH/GRT/FA/CONS), Remarks. MAJ_CAT / GEN_ART / CLR are taken from the product master (FA / CONS: GEN_ART = the ref article, MAJ_CAT from the FA &amp; CONS MBQ).
          </div>
        </div>
        <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 4 }}>
            <span style={{ fontSize: 9, fontWeight: 700, color: C.textSub }}>Default Type:</span>
            <select value={defaultAllocType} disabled={busy}
              onChange={e => { stale(); setDefaultAllocType(e.target.value) }}
              title="Applied to rows without their own Alloc_Type column/value"
              style={{ fontSize: 10, padding: '4px 6px', borderRadius: 4,
                       border: `1px solid ${C.border}`, background: '#fff',
                       color: C.text, outline: 'none' }}>
              <option value="FRESH">FRESH</option>
              <option value="GRT">GRT</option>
              <option value="FA">FA (FA &amp; CONS)</option>
              <option value="CONS">CONS (FA &amp; CONS)</option>
            </select>
          </div>
          <button onClick={() => fileRef.current?.click()} disabled={busy || !canAdd}
            title={canAdd ? undefined : "Needs the 'Add' permission on Manual Entry (Settings → Roles)"}
            style={{ display: 'flex', alignItems: 'center', gap: 5, fontSize: 10,
                     padding: '5px 12px', borderRadius: 4, border: `1px solid ${C.primary}`,
                     background: '#fff', color: C.primary, cursor: canAdd ? 'pointer' : 'not-allowed', fontWeight: 600,
                     opacity: busy || !canAdd ? 0.5 : 1 }}>
            <Upload size={12}/> Choose file
          </button>
          <button onClick={downloadSample}
            style={{ display: 'flex', alignItems: 'center', gap: 5, fontSize: 10,
                     padding: '5px 12px', borderRadius: 4, border: `1px solid ${C.border}`,
                     background: '#fff', color: C.textSub, cursor: 'pointer', fontWeight: 600 }}>
            <Download size={12}/> Sample Template
          </button>
          {!bulkMode && (
            <div style={{ fontSize: 9, color: C.textMuted }}>
              or enter rows manually below
            </div>
          )}
          <input ref={fileRef} type="file" accept=".csv,.xlsx,.xls" onChange={handleFile}
            style={{ display: 'none' }}/>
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
                Bulk upload mode — {bulkCount.toLocaleString()} rows ready{fileName ? ` (${fileName})` : ''}
              </div>
              <div style={{ fontSize: 10, color: C.textMuted, marginTop: 2 }}>
                Editable table is hidden for {'>'}{BULK_THRESHOLD} rows. Rows submit in batches of {SUBMIT_CHUNK.toLocaleString()}.
              </div>
            </div>
            <div style={{ flex: 1 }}/>
            <button onClick={exitBulkMode} disabled={busy}
              style={{ display: 'flex', alignItems: 'center', gap: 4, fontSize: 10,
                       padding: '4px 10px', borderRadius: 4, border: `1px solid ${C.border}`,
                       background: '#fff', color: C.textSub, cursor: 'pointer',
                       opacity: busy ? 0.5 : 1 }}>
              <X size={11}/> Clear & Switch to Manual
            </button>
          </div>

          {/* First 5 rows preview */}
          <div style={{ fontSize: 9, fontWeight: 700, color: C.textSub,
                        letterSpacing: '.05em', marginBottom: 6 }}>
            <FileText size={10} style={{ display: 'inline', marginRight: 4, verticalAlign: 'middle' }}/>
            FIRST 5 ROWS (preview)
          </div>
          <div style={{ overflowX: 'auto' }}>
            <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 10 }}>
              <thead>
                <tr style={{ background: C.bg }}>
                  {['Row','SRC RDC','ST_CD','Article','Qty','MAJ_CAT','GEN_ART','CLR','Type','Remarks'].map(h => (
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
                    <td style={{ padding: '4px 8px', color: C.textMuted }}>{r.row}</td>
                    <td style={{ padding: '4px 8px' }}>{r.rdc}</td>
                    <td style={{ padding: '4px 8px' }}>{r.st_cd}</td>
                    <td style={{ padding: '4px 8px', fontFamily: 'monospace' }}>{r.article_number}</td>
                    <td style={{ padding: '4px 8px', textAlign: 'right' }}>{r.alloc_qty}</td>
                    <td style={{ padding: '4px 8px' }}>{r.maj_cat}</td>
                    <td style={{ padding: '4px 8px', fontFamily: 'monospace' }}>{r.gen_art_number}</td>
                    <td style={{ padding: '4px 8px' }}>{r.clr}</td>
                    <td style={{ padding: '4px 8px' }}>
                      <span style={{ fontSize: 8, fontWeight: 700, padding: '2px 6px', borderRadius: 3,
                                     background: typeColor(r.alloc_type || defaultAllocType) + '22',
                                     color: typeColor(r.alloc_type || defaultAllocType) }}>
                        {r.alloc_type || `${defaultAllocType}*`}
                      </span>
                    </td>
                    <td style={{ padding: '4px 8px', color: C.textMuted }}>{r.remarks}</td>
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
        </div>
      )}

      {/* MANUAL MODE — editable table */}
      {!bulkMode && (
        <div style={{ background: C.card, border: `1px solid ${C.border}`, borderRadius: 8,
                      padding: 12, marginBottom: 12, overflowX: 'auto' }}>
          <div style={{ display: 'flex', alignItems: 'baseline', gap: 10, marginBottom: 8 }}>
            <div style={{ fontSize: 10, fontWeight: 700, color: C.textSub,
                          letterSpacing: '.05em' }}>ALLOCATION ROWS</div>
            <div style={{ fontSize: 9, color: C.textMuted }}>
              Store RDC is filled from the store master by ST_CD.
            </div>
          </div>
          <table style={{ width: '100%', borderCollapse: 'collapse', minWidth: 1100 }}>
            <thead>
              <tr style={{ background: C.bg }}>
                {['#', 'SRC RDC (dispatch)', 'ST_CD', 'Article Number', 'Alloc Qty', 'MAJ_CAT', 'GEN_ART_NUMBER', 'CLR', 'Type', 'Remarks', ''].map((h, i) => (
                  <th key={i} style={{ padding: '6px 8px', textAlign: 'left', fontSize: 9,
                                       fontWeight: 700, color: C.textSub, letterSpacing: '.05em',
                                       borderBottom: `1px solid ${C.border}` }}>
                    {h}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {rows.map((r, i) => {
                const ln = lineByPos.get(i + 1)
                const bad = ln && ln.status !== 'OK'
                const part = bad && ln.result === 'REVISE'
                const revised = r.asked_qty != null && cellText(r.asked_qty) !== cellText(r.alloc_qty)
                return (
                <tr key={i} style={{ borderBottom: `1px solid ${C.border}`,
                                     background: part ? '#fffbeb' : bad ? '#fef2f2' : ln ? '#f0fdf4' : undefined }}>
                  <td style={{ padding: '4px 6px', width: 34, fontSize: 9, color: part ? C.amber : bad ? C.red : C.textMuted,
                               whiteSpace: 'nowrap' }}
                      title={bad ? [ln.error_text, ln.suggest_text].filter(Boolean).join(' — ') : undefined}>
                    {bad ? <AlertTriangle size={10} style={{ verticalAlign: 'middle' }}/> : ln ? <CheckCircle size={10} color={C.green} style={{ verticalAlign: 'middle' }}/> : null} {i + 1}
                  </td>
                  <td style={{ padding: '4px 6px', width: '9%' }}>
                    <input value={r.rdc} onChange={e => setRow(i, 'rdc', e.target.value)}
                      placeholder="DW01" style={_inp}/>
                  </td>
                  <td style={{ padding: '4px 6px', width: '9%' }}>
                    <input value={r.st_cd} onChange={e => setRow(i, 'st_cd', e.target.value)}
                      placeholder="S001" style={_inp}/>
                  </td>
                  <td style={{ padding: '4px 6px', width: '15%' }}>
                    <input value={r.article_number}
                      onChange={e => setRow(i, 'article_number', e.target.value)}
                      placeholder="1234567890" style={{ ..._inp, fontFamily: 'monospace' }}/>
                  </td>
                  <td style={{ padding: '4px 6px', width: '8%' }}>
                    <input type="number" min="0" step="1"
                      value={r.alloc_qty} onChange={e => setRow(i, 'alloc_qty', e.target.value)}
                      placeholder="0" style={{ ..._inp, textAlign: 'right' }}/>
                    {part && ln.suggested_qty > 0 && (
                      <div style={{ fontSize: 8, color: C.amber, textAlign: 'right', marginTop: 1 }}>fits {n0(ln.suggested_qty)}</div>
                    )}
                    {revised && !part && (
                      <div style={{ fontSize: 8, color: C.textMuted, textAlign: 'right', marginTop: 1 }}>asked {r.asked_qty}</div>
                    )}
                  </td>
                  <td style={{ padding: '4px 6px', width: '12%' }}>
                    <input value={r.maj_cat} onChange={e => setRow(i, 'maj_cat', e.target.value)}
                      placeholder="(from master)" style={_inp}/>
                  </td>
                  <td style={{ padding: '4px 6px', width: '11%' }}>
                    <input value={r.gen_art_number} onChange={e => setRow(i, 'gen_art_number', e.target.value)}
                      placeholder="(from master)" style={{ ..._inp, fontFamily: 'monospace' }}/>
                  </td>
                  <td style={{ padding: '4px 6px', width: '7%' }}>
                    <input value={r.clr} onChange={e => setRow(i, 'clr', e.target.value)}
                      placeholder="(from master)" style={_inp}/>
                  </td>
                  <td style={{ padding: '4px 6px', width: '8%' }}>
                    <select value={r.alloc_type || ''}
                      onChange={e => setRow(i, 'alloc_type', e.target.value)}
                      title="Blank = page default" style={_inp}>
                      <option value="">({defaultAllocType})</option>
                      <option value="FRESH">FRESH</option>
                      <option value="GRT">GRT</option>
                      <option value="FA">FA</option>
                      <option value="CONS">CONS</option>
                      {r.alloc_type && !ALLOC_TYPES.includes(r.alloc_type) && (
                        <option value={r.alloc_type}>{r.alloc_type} (not valid)</option>
                      )}
                    </select>
                  </td>
                  <td style={{ padding: '4px 6px', width: '15%' }}>
                    <input value={r.remarks} onChange={e => setRow(i, 'remarks', e.target.value)}
                      placeholder="optional note" style={_inp}/>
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
                )
              })}
            </tbody>
          </table>
          <div style={{ display: 'flex', gap: 8, marginTop: 10, alignItems: 'center' }}>
            <button onClick={addRow}
              style={{ display: 'flex', alignItems: 'center', gap: 4, fontSize: 10,
                       padding: '4px 10px', borderRadius: 4, border: `1px solid ${C.border}`,
                       background: '#fff', color: C.textSub, cursor: 'pointer' }}>
              <Plus size={11}/> Add Row
            </button>
          </div>
        </div>
      )}

      {/* Progress bar (shown during submit) */}
      {progress && (
        <div style={{ background: C.card, border: `1px solid ${C.primary}`, borderRadius: 8,
                      padding: 12, marginBottom: 12 }}>
          <div style={{ display: 'flex', justifyContent: 'space-between',
                        fontSize: 10, fontWeight: 600, color: C.text, marginBottom: 6 }}>
            <span>{progress.batch
              ? `Batch ${progress.batch} of ${progress.batches}: saving and adjusting MSA / Grid…`
              : 'Uploading…'}</span>
            <span>{progress.sent.toLocaleString()} / {progress.total.toLocaleString()} rows</span>
          </div>
          <div style={{ background: C.bg, borderRadius: 4, overflow: 'hidden', height: 6 }}>
            <div style={{
              width: `${(progress.sent / progress.total) * 100}%`,
              height: '100%', background: C.primary,
              transition: 'width 0.3s ease',
            }}/>
          </div>
        </div>
      )}

      {/* Check + Submit (approval on → Check + Send for approval) */}
      <div style={{ display: 'flex', gap: 8, alignItems: 'center', marginBottom: reqMode ? 6 : 12, flexWrap: 'wrap' }}>
        <div style={{ flex: 1, fontSize: 10, color: C.textMuted }}>
          {check && !check.submitted
            ? `Checked ${istStamp(check.checked_at).slice(11, 16)} IST — ${check.ok_rows.toLocaleString()} OK, ${check.error_rows.toLocaleString()} with errors`
              + (check.revise_rows ? ` (${check.revise_rows.toLocaleString()} fit with a smaller qty)` : '')
              + (reqMode
                ? (apOk?.DIRECT ? '. Submit saves only the OK rows — no approval needed for them.'
                  : '. Send for approval sends the OK rows as one request — nothing is saved until it is approved.')
                  + (check.approve_rows > 0
                    ? ` ${check.approve_rows.toLocaleString()} row(s) failed only the stock / MAJ_CAT need check — correct them, or send them too for the approver to approve as they are.`
                    : '')
                : '. Submit saves only the OK rows.'
                  + (check.approve_rows > 0
                    ? (check.may_approve
                      ? ` Approve & Submit also saves the ${check.approve_rows.toLocaleString()} row(s) that failed only the stock / MAJ_CAT need check, as they are.`
                      : ` ${check.approve_rows.toLocaleString()} row(s) failed only the stock / MAJ_CAT need check — correct them, or ask an admin / approver to approve them as they are.`)
                    : ''))
            : reqMode
              ? 'A file is checked as soon as it is uploaded: stock and MAJ_CAT need, row by row. Manual Entry needs approval: the checked rows go as one request, and nothing is saved until it is approved.'
              : 'A file is checked as soon as it is uploaded: stock and MAJ_CAT need, row by row, before anything is saved. Submit checks again and saves only the rows that pass.'}
          {check?.approval?.on === null && (
            <div style={{ color: C.red, marginTop: 2 }}>{check.approval.error}</div>
          )}
        </div>
        <button onClick={() => runCheck()} disabled={busy || !submittable || !canAdd}
          title={canAdd ? 'Check stock and MAJ_CAT need — nothing is saved' : "Needs the 'Add' permission on Manual Entry (Settings → Roles)"}
          style={{ display: 'flex', alignItems: 'center', gap: 5, fontSize: 11, fontWeight: 700,
                   padding: '8px 18px', borderRadius: 5, border: `1px solid ${C.blue}`,
                   background: '#fff', color: (busy || !submittable || !canAdd) ? C.textMuted : C.blue,
                   cursor: (busy || !submittable || !canAdd) ? 'not-allowed' : 'pointer' }}>
          {checking
            ? <><RefreshCw size={12} style={{ animation: 'spin 1s linear infinite' }}/> Checking…</>
            : <><SearchCheck size={12}/> Check</>}
        </button>
        {reqMode && check && !check.submitted && check.approve_rows > 0 && (
          <button onClick={() => sendForApproval(true)} disabled={busy || !submittable || !canAdd || !apAll || !!apAll.ERROR}
            title={apAll?.ERROR || `Send the ${check.ok_rows.toLocaleString()} OK row(s) and the ${check.approve_rows.toLocaleString()} row(s) that failed only `
              + `the stock / MAJ_CAT need check — the approver approves those as they are. ${apAll?.DIRECT ? 'No approval needed: saved at once.' : `Waits for ${approverText(apAll) || 'the approvers'}.`} `
              + 'Rows with a data error are never sent.'}
            style={{ display: 'flex', alignItems: 'center', gap: 5, fontSize: 11, fontWeight: 700,
                     padding: '8px 18px', borderRadius: 5, border: `1px solid ${C.amber}`,
                     background: busy ? '#fff' : '#fffbeb', color: busy ? C.textMuted : C.amber,
                     cursor: busy ? 'not-allowed' : 'pointer' }}>
            <ShieldCheck size={12}/> {apAll?.DIRECT ? 'Submit' : 'Send'} incl. {check.approve_rows.toLocaleString()} over the check
            ({(check.ok_rows + check.approve_rows).toLocaleString()} rows)
          </button>
        )}
        {reqMode && (
          <button onClick={() => sendForApproval(false)}
            disabled={busy || !submittable || !canAdd || (check && !check.submitted && (!check.ok_rows || !apOk || !!apOk.ERROR))}
            title={!canAdd ? "Needs the 'Add' permission on Manual Entry (Settings → Roles)"
              : apOk?.ERROR || (apOk?.DIRECT ? `No approval needed — ${apOk.NOTE || 'saved at once'}`
                : apOk ? `Waits for ${approverText(apOk) || 'the approvers'}` : 'Checks the rows, then sends the OK rows')}
            style={{ display: 'flex', alignItems: 'center', gap: 5, fontSize: 11, fontWeight: 700,
                     padding: '8px 22px', borderRadius: 5, border: 'none',
                     background: (busy || !submittable || !canAdd) ? C.textMuted : C.primary,
                     color: '#fff', cursor: (busy || !submittable || !canAdd) ? 'not-allowed' : 'pointer' }}>
            {submitting
              ? <><RefreshCw size={12} style={{ animation: 'spin 1s linear infinite' }}/> Sending…</>
              : <><Send size={12}/> {apOk?.DIRECT ? 'Submit (no approval needed)' : 'Send for approval'}
                  {check && !check.submitted ? ` (${check.ok_rows.toLocaleString()} OK rows)`
                    : bulkMode ? ` (${bulkCount.toLocaleString()} rows)` : ''}</>}
          </button>
        )}
        {!reqMode && check && !check.submitted && check.may_approve && check.approve_rows > 0 && (
          <button onClick={() => handleSubmit(true)} disabled={busy || !submittable || !canAdd}
            title={`Save the ${check.ok_rows.toLocaleString()} OK row(s) and the ${check.approve_rows.toLocaleString()} row(s) that failed only `
              + 'the stock / MAJ_CAT need check, as they are — you approve them (remarks "APPROVED BY you"). '
              + 'Rows with a data error are never saved.'}
            style={{ display: 'flex', alignItems: 'center', gap: 5, fontSize: 11, fontWeight: 700,
                     padding: '8px 18px', borderRadius: 5, border: `1px solid ${C.amber}`,
                     background: busy ? '#fff' : '#fffbeb', color: busy ? C.textMuted : C.amber,
                     cursor: busy ? 'not-allowed' : 'pointer' }}>
            <ShieldCheck size={12}/> Approve & Submit ({(check.ok_rows + check.approve_rows).toLocaleString()} rows,&nbsp;
            {check.approve_rows.toLocaleString()} without correction)
          </button>
        )}
        {!reqMode && (
          <button onClick={() => handleSubmit(false)} disabled={busy || !submittable || !canAdd}
            title={canAdd ? undefined : "Needs the 'Add' permission on Manual Entry (Settings → Roles)"}
            style={{ display: 'flex', alignItems: 'center', gap: 5, fontSize: 11, fontWeight: 700,
                     padding: '8px 22px', borderRadius: 5, border: 'none',
                     background: (busy || !submittable || !canAdd) ? C.textMuted : C.primary,
                     color: '#fff', cursor: (busy || !submittable || !canAdd) ? 'not-allowed' : 'pointer' }}>
            {submitting
              ? <><RefreshCw size={12} style={{ animation: 'spin 1s linear infinite' }}/> Submitting…</>
              : <><Send size={12}/> Submit Manual Allocation
                  {check && !check.submitted ? ` (${check.ok_rows.toLocaleString()} OK rows)`
                    : bulkMode ? ` (${bulkCount.toLocaleString()} rows)` : ''}</>}
          </button>
        )}
      </div>

      {/* Approval on: a note for the approver + who approves these rows */}
      {reqMode && (
        <div style={{ display: 'flex', gap: 8, alignItems: 'center', marginBottom: 12, flexWrap: 'wrap', fontSize: 10 }}>
          <input value={note} onChange={e => setNote(e.target.value)} maxLength={400} disabled={busy}
            placeholder="Note for the approver (why these rows) — optional"
            style={{ ..._inp, flex: '1 1 320px', width: 'auto', padding: '5px 8px' }}/>
          <span style={{ color: C.textSub, display: 'flex', alignItems: 'center', gap: 4 }}>
            <Users size={12}/>
            {check && !check.submitted
              ? (apOk?.ERROR ? <span style={{ color: C.red }}>{apOk.ERROR}</span>
                : apOk?.DIRECT ? <>No approval needed for these rows — {apOk.NOTE || 'saved at once'}</>
                  : apOk ? <>Approves: <b>{approverText(apOk) || apOk.WAITING || '—'}</b>{apOk.ENGINE_NAME ? ` (${apOk.ENGINE_NAME})` : ''}{apOk.RULE ? ` · ${apOk.RULE}` : ''}
                    {apAll && !apAll.ERROR && apAll.RULE !== apOk.RULE && <> — with the rows over the check: <b>{approverText(apAll) || apAll.WAITING}</b>{apAll.ENGINE_NAME ? ` (${apAll.ENGINE_NAME})` : ''}</>}</>
                    : 'Press Check to see who approves these rows')
              : 'Press Check to see who approves these rows'}
          </span>
          <button onClick={() => setQ({ tab: 'levels' })}
            style={{ fontSize: 10, color: C.primary, background: 'none', border: 'none', cursor: 'pointer', textDecoration: 'underline' }}>
            Who approves
          </button>
        </div>
      )}

      {/* The request just sent */}
      {reqResult && (
        <div style={{ background: reqResult.direct ? '#f0fdf4' : '#eef2ff',
                      border: `1px solid ${reqResult.direct ? '#bbf7d0' : '#c7d2fe'}`, borderRadius: 8,
                      padding: '10px 14px', marginBottom: 12, display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
          {reqResult.direct ? <CheckCircle size={14} color={C.green}/> : <Clock size={14} color={C.primary}/>}
          <span style={{ fontSize: 10, fontWeight: 600, color: reqResult.direct ? C.green : C.primary, flex: 1 }}>
            {reqResult.message || `REQ-${reqResult.id} sent`} — {reqResult.rows.toLocaleString()} row(s).
            {reqResult.error_rows > 0 && ` ${reqResult.error_rows.toLocaleString()} row(s) with errors were not sent and are left above for correction.`}
          </span>
          {reqResult.id && (
            <button onClick={() => setQ({ req: String(reqResult.id) })}
              style={{ fontSize: 10, fontWeight: 700, padding: '4px 10px', borderRadius: 4,
                       border: `1px solid ${C.primary}`, background: '#fff', color: C.primary, cursor: 'pointer' }}>
              Open REQ-{reqResult.id}
            </button>
          )}
        </div>
      )}

      {/* The last upload, batch by batch (2026-12-14): Saved / Refused / Not sent, MSA / Grid adjusted, resume */}
      {upload && (
        <UploadBatches up={upload} busy={busy} onResume={resumeUpload} onReapply={reapplyAdjust}
                       onClose={() => { setUpload(null); uploadRef.current = null }}/>
      )}

      {check && <CheckPanel check={check} onApply={canAdd && !busy && !check.submitted ? applySuggested : null}/>}
      </>)}

      <style>{`@keyframes spin { to { transform: rotate(360deg) } }`}</style>
    </div>
  )
}

/* The last upload's batches (2026-12-14, DEV hand-off A-extra): each batch Saved / Refused / Not sent with its rows
   and the MSA / Grid adjustment; "Send the remaining batches" sends only the batches not saved (same session, so
   a batch the server already holds is never saved twice); "Re-apply adjustment" when a batch skipped a table;
   the rows not saved as Excel, to correct and send alone. */
const BATCH_LOOK = {
  saved:    { label: 'Saved',    color: C.green },
  refused:  { label: 'Refused',  color: C.red },
  not_sent: { label: 'Not sent', color: C.amber },
  sending:  { label: 'Sending…', color: C.primary },
  waiting:  { label: 'Waiting',  color: C.textMuted },
  unknown:  { label: 'Checking…', color: C.textMuted },
}

// access: export-open — the user's own rows of refused / not sent batches, to correct and upload again
function downloadNotSaved(up) {
  const bs = up.batches.filter(b => b.status === 'refused' || b.status === 'not_sent')
  if (!bs.length) return
  const head = ['SRC_RDC', 'ST_CD', 'Article_Number', 'Alloc_Qty', 'Alloc_Type', 'MAJ_CAT', 'GEN_ART_NUMBER', 'CLR',
                'Remarks', 'ROW', 'BATCH', 'STATUS', 'REASON']
  const data = []
  for (const b of bs) {
    const why = new Map((b.lines || []).map(l => [l.row, l.error_text || (l.errors || []).join(', ')]))
    for (const r of b.src) {
      data.push([r.rdc, r.st_cd, r.article_number, r.alloc_qty, r.alloc_type, r.maj_cat, r.gen_art_number, r.clr,
                 r.remarks, r.row, b.no, BATCH_LOOK[b.status].label, why.get(r.row) || b.error])
    }
  }
  const ws = XLSX.utils.aoa_to_sheet([head, ...data])
  ws['!cols'] = [8, 8, 16, 9, 10, 14, 14, 8, 22, 6, 6, 9, 80].map(w => ({ wch: w }))
  const wb = XLSX.utils.book_new()
  XLSX.utils.book_append_sheet(wb, ws, 'Rows not saved')
  XLSX.writeFile(wb, `Manual_Entry_not_saved_${up.sessionId}.xlsx`)
}

function UploadBatches({ up, busy, onResume, onReapply, onClose }) {
  const by = (s) => up.batches.filter(b => b.status === s)
  const saved = by('saved')
  const notSent = by('not_sent')
  const refused = by('refused')
  const rows = saved.reduce((s, b) => s + b.inserted, 0)
  const notAdjusted = saved.filter(b => b.adjusted && !b.adjusted.ok)
  const adjustOpen = notAdjusted.length > 0 || (up.adjustPending || []).length > 0
  const allSaved = !notSent.length && !refused.length && !by('sending').length && !by('waiting').length
  const tone = allSaved && !adjustOpen ? C.green : C.amber
  const btn = (color) => ({ display: 'inline-flex', alignItems: 'center', gap: 5, padding: '4px 10px', fontSize: 10,
                            fontWeight: 600, border: `1px solid ${color}`, borderRadius: 6, background: '#fff', color,
                            cursor: busy ? 'not-allowed' : 'pointer', opacity: busy ? 0.6 : 1 })
  return (
    <div style={{ background: allSaved && !adjustOpen ? '#f0fdf4' : '#fffbeb', border: `1px solid ${allSaved && !adjustOpen ? '#bbf7d0' : '#fde68a'}`,
                  borderRadius: 8, padding: '10px 14px', marginBottom: 12 }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
        <CheckCircle size={14} color={tone}/>
        <span style={{ fontSize: 10, fontWeight: 600, color: tone, flex: 1 }}>
          Upload {up.sessionId}: {saved.length} of {up.batches.length} batch(es) saved — {rows.toLocaleString()} rows
          in ARS_PEND_ALC{up.errorRows > 0 ? `; ${up.errorRows.toLocaleString()} row(s) failed the check and were not sent` : ''}.
          {' '}MSA / Grid adjusted: {saved.length ? (adjustOpen ? `no (${notAdjusted.length || (up.adjustPending || []).length} batch(es) skipped a table)` : 'yes') : '—'}
        </span>
        {notSent.length > 0 && (
          <button style={btn(C.primary)} disabled={busy} onClick={onResume}>
            <Send size={11}/> Send the remaining batches ({notSent.length})
          </button>
        )}
        {adjustOpen && (
          <button style={btn(C.amber)} disabled={busy} onClick={onReapply}>
            <RefreshCw size={11}/> Re-apply adjustment
          </button>
        )}
        {(notSent.length > 0 || refused.length > 0) && (
          <button style={btn(C.textSub)} onClick={() => downloadNotSaved(up)}>
            <Download size={11}/> Rows not saved
          </button>
        )}
        <button style={{ ...btn(C.textMuted), border: 'none', padding: 2 }} title="Close" onClick={onClose}><X size={12}/></button>
      </div>
      <table data-table-id="manual-upload-batches" style={{ marginTop: 6, borderCollapse: 'collapse', fontSize: 10, width: '100%' }}>
        <thead>
          <tr style={{ color: C.textSub, textAlign: 'left' }}>
            <th style={{ padding: '2px 6px' }}>Batch</th>
            <th style={{ padding: '2px 6px' }}>Rows</th>
            <th style={{ padding: '2px 6px', textAlign: 'right' }}>Lines</th>
            <th style={{ padding: '2px 6px', textAlign: 'right' }}>Qty</th>
            <th style={{ padding: '2px 6px' }}>State</th>
            <th style={{ padding: '2px 6px' }}>MSA / Grid adjusted</th>
            <th style={{ padding: '2px 6px' }}>Note</th>
          </tr>
        </thead>
        <tbody>
          {up.batches.map(b => (
            <tr key={b.no} style={{ borderTop: `1px solid ${C.border}` }}>
              <td style={{ padding: '2px 6px' }}>{b.no} of {up.batches.length}</td>
              <td style={{ padding: '2px 6px' }}>{b.from.toLocaleString()}–{b.to.toLocaleString()}</td>
              <td style={{ padding: '2px 6px', textAlign: 'right' }}><Fig v={b.src.length}/></td>
              <td style={{ padding: '2px 6px', textAlign: 'right' }}><Fig v={b.qty}/></td>
              <td style={{ padding: '2px 6px', fontWeight: 600, color: BATCH_LOOK[b.status]?.color }}>{BATCH_LOOK[b.status]?.label || b.status}</td>
              <td style={{ padding: '2px 6px' }}>
                {b.status !== 'saved' || b.already ? '' : !b.adjusted ? (b.lostReply ? 'see the line above' : '')
                  : b.adjusted.ok ? (b.adjusted.reapplied ? 'yes (re-applied)' : 'yes')
                  : `no — ${(b.adjusted.skipped || []).length || 'all'} table(s) skipped`}
              </td>
              <td style={{ padding: '2px 6px', color: b.status === 'saved' ? C.textSub : C.red }}>
                {b.status === 'saved'
                  ? [b.already && 'already saved before (not saved twice)', b.lostReply && 'the reply was lost; the server holds this batch',
                     b.approved > 0 && `${b.approved.toLocaleString()} approved without correction`].filter(Boolean).join(' · ')
                  : b.error}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      {up.stateError && <div style={{ fontSize: 10, color: C.red, marginTop: 4 }}>Upload state not read: {up.stateError}</div>}
    </div>
  )
}

/* Manual Entry's own box in the request window (2026-12-11): the rows not saved yet, checked against TODAY's
   stock / MAJ_CAT need (they may have moved since the send) — what an approval would save now — and every row
   as Excel. A waiting request the user may decide is checked on open; otherwise on "Check now". */
function ManualReqBox({ d, canRows }) {
  const [res, setRes] = useState(null)
  const [busy, setBusy] = useState(false)
  const [open, setOpen] = useState(false)
  const id = d?.REQ_ID
  const run = useCallback(async () => {
    if (!id) return
    setBusy(true)
    try {
      const r = await pendAlcAPI.manualApprovalRecheck(id)
      setRes(r.data)
    } catch (e) {
      toast.error(errText(e, 'Check failed'))
    } finally {
      setBusy(false)
    }
  }, [id])
  useEffect(() => { setRes(null); if (d?.STATUS === 'PARKED' && d?.CAN_DECIDE) run() }, [id, d?.STATUS, d?.CAN_DECIDE, run])
  const rowsXlsx = async () => {
    setBusy(true)
    try {
      const r = await pendAlcAPI.manualApprovalRows(id)
      saveBlob(r, `Manual_Entry_REQ-${id}.xlsx`)
    } catch (e) {
      let msg = errText(e, 'Download failed')
      const b = e?.response?.data
      if (b instanceof Blob) {
        try { const j = JSON.parse(await b.text()); msg = typeof j.detail === 'string' ? j.detail : msg } catch { /* keep msg */ }
      }
      toast.error(msg)
    } finally {
      setBusy(false)
    }
  }
  const todo = res ? res.ROWS : 0
  const tile = (label, rows, qty, tone, tip) => (
    <div title={tip} style={{ border: `1px solid ${C.border}`, borderRadius: 6, padding: '4px 10px', background: '#fff', minWidth: 120 }}>
      <div style={{ fontSize: 9, color: C.textSub, fontWeight: 700 }}>{label}</div>
      <div style={{ fontSize: 12, fontWeight: 800, color: rows ? tone : C.textMuted }}>
        <Fig v={rows}/> <span style={{ fontSize: 9, fontWeight: 500, color: C.textSub }}>rows{qty != null && <> · <Fig v={qty}/> pcs</>}</span>
      </div>
    </div>
  )
  const cols = [
    { key: 'MAJ_CAT', label: 'MAJ_CAT', w: 120, render: r => <b>{r.MAJ_CAT}</b> },
    { key: 'ROWS', label: 'ROWS', align: 'right' }, { key: 'QTY', label: 'PCS', align: 'right' },
    { key: 'OK_ROWS', label: 'OK ROWS', align: 'right' }, { key: 'OK_QTY', label: 'OK PCS', align: 'right' },
    { key: 'OVER_ROWS', label: 'OVER THE CHECK ROWS', align: 'right' }, { key: 'OVER_QTY', label: 'OVER THE CHECK PCS', align: 'right' },
    { key: 'FIX_ROWS', label: 'DATA ERROR ROWS', align: 'right' }, { key: 'FIX_QTY', label: 'DATA ERROR PCS', align: 'right' },
    { key: 'WHY', label: 'WHY', w: 280, wrap: true },
  ]
  const sum = (rs, k) => rs.reduce((s, r) => s + (Number(r[k]) || 0), 0)
  const totals = (rs) => Object.fromEntries(['ROWS', 'QTY', 'OK_ROWS', 'OK_QTY', 'OVER_ROWS', 'OVER_QTY', 'FIX_ROWS', 'FIX_QTY']
    .map(k => [k, sum(rs, k)]))
  return (
    <div className="mt-2 rounded border border-indigo-100 bg-indigo-50/40 p-2 text-xs space-y-2">
      <div className="flex flex-wrap items-center gap-2">
        <b className="text-indigo-900">The rows against today's stock / MAJ_CAT need</b>
        <button disabled={busy} onClick={run}
          className="flex items-center gap-1 px-2 py-1 rounded border border-indigo-300 bg-white text-indigo-700 hover:bg-indigo-50 disabled:opacity-50">
          {busy ? <RefreshCw size={11} style={{ animation: 'spin 1s linear infinite' }}/> : <SearchCheck size={11}/>} Check now
        </button>
        {canRows && (
          <button disabled={busy} onClick={rowsXlsx}
            className="flex items-center gap-1 px-2 py-1 rounded border border-gray-300 bg-white text-gray-700 hover:bg-gray-50 disabled:opacity-50">
            <Download size={11}/> Rows (Excel)
          </button>
        )}
        {d?.STATUS === 'PARKED' && (
          <span className="text-gray-500">Approving saves the OK rows and the rows over the check (as they are, REMARKS "REQ-{id} APPROVED AS IS"); a data error refuses the approval.</span>
        )}
      </div>
      {res && (
        <>
          <div className="flex flex-wrap gap-2">
            {tile('NOT SAVED YET', todo, res.QTY, C.text, 'Rows of this request (your data scope) not saved to pending yet')}
            {tile('OK NOW', res.OK_ROWS, res.OK_QTY, C.green, 'Pass the stock and MAJ_CAT need check today')}
            {tile('OVER THE CHECK', res.OVER_ROWS, res.OVER_QTY, C.amber, 'Over the free stock / MAJ_CAT need today — an approval saves them as they are')}
            {tile('DATA ERROR', res.FIX_ROWS, res.FIX_QTY, C.red, 'Store / article / qty is wrong now — the approval is refused until the maker resends a corrected file')}
            {res.WRITTEN_ROWS > 0 && tile('SAVED ALREADY', res.WRITTEN_ROWS, null, C.green, 'Rows of this request already saved to pending')}
          </div>
          {res.WHY && <div className="text-gray-700"><b>Why:</b> {res.WHY}</div>}
          {(res.by_maj_cat || []).length > 0 && (
            <div>
              <button onClick={() => setOpen(o => !o)} className="text-indigo-700 underline">
                {open ? 'Hide' : 'Show'} by MAJ_CAT ({res.by_maj_cat.length})
              </button>
              {open && (
                <div className="mt-1">
                  <GhTable id="manualReqByMajCat" prefsPrefix={PREFS} exportPage={PAGE} rows={res.by_maj_cat} columns={cols}
                    rowKey={r => r.MAJ_CAT} totals={totals} maxHeight="40vh" emptyText="No rows" fit/>
                </div>
              )}
            </div>
          )}
        </>
      )}
    </div>
  )
}

const RESULT_TONE = { OK: C.green, REVISE: C.amber, ERROR: C.red }
const resultOf = (r) => r.result || (r.status === 'OK' ? 'OK' : 'ERROR')
const ResultCell = ({ r }) => (
  <span style={{ color: RESULT_TONE[resultOf(r)], fontWeight: 700 }}>{RESULT_LABEL[resultOf(r)] || resultOf(r)}</span>
)
const qtyVal = (r) => (typeof r.alloc_qty === 'number' ? r.alloc_qty : r.alloc_qty || '')
// a qty that is not a whole number shows as typed (2.5), not rounded by the table to 3
const qtyCell = (r) => {
  const v = r.alloc_qty
  return <span>{typeof v === 'number' ? (Number.isInteger(v) ? v.toLocaleString('en-IN') : String(v)) : (v || '')}</span>
}
const sumOf = (rs, k) => rs.reduce((s, r) => s + (typeof r[k] === 'number' ? r[k] : 0), 0)
const rowTone = (r) => (resultOf(r) === 'OK' ? '' : resultOf(r) === 'REVISE' ? 'bg-amber-50' : 'bg-red-50')

// Column groups of the check table in their default order: the row → what fits and why →
// the stock figures → the MAJ_CAT need figures → master data. Anyone can move a column or a
// whole group (Columns, or drag a header); the order is kept per browser, Reset order brings this back.
const CHECK_BANDS = [
  { key: 'ROW', label: 'YOUR ROW', head: 'bg-slate-100 text-slate-700', th: 'bg-slate-50', line: 'border-l-slate-300',
    tip: 'The row as entered or uploaded (MAJ_CAT from the product master)' },
  { key: 'RES', label: 'RESULT + SUGGESTED QTY', head: 'bg-indigo-100 text-indigo-800', th: 'bg-indigo-50', line: 'border-l-indigo-300',
    tip: 'OK = saved as asked · Part fits = refused for stock / MAJ_CAT need, the suggested qty fits · Error = nothing fits or the row needs fixing' },
  { key: 'STK', label: 'STOCK AT SRC RDC (MSA)', head: 'bg-teal-100 text-teal-800', th: 'bg-teal-50', line: 'border-l-teal-300',
    tip: 'ARS_MSA_TOTAL FNL_Q (stock − pending − hold) at the SRC RDC for the article and type — shown for GRT rows, checked only for FRESH / blank rows' },
  { key: 'NEED', label: 'STORE MAJ_CAT NEED (ARS_GRID_MJ)', head: 'bg-violet-100 text-violet-800', th: 'bg-violet-50', line: 'border-l-violet-300',
    tip: 'need = ROUND(MBQ × Listing growth %) − STK_TTL (store stock incl. open pending)' },
  { key: 'MST', label: 'PRODUCT MASTER + NOTES', head: 'bg-gray-200 text-gray-600', th: 'bg-gray-100', line: 'border-l-gray-300',
    tip: 'GEN_ART / CLR from the product master, what the check changed, your remarks' },
]

/* The last Check: totals, reasons, the error download, "Use suggested qty" and one row per entry. */
function CheckPanel({ check, onApply }) {
  const [view, setView] = useState('all')          // all | OK | REVISE | ERROR | APPROVE | <error code>
  const [detail, setDetail] = useState(null)
  const lines = useMemo(() => check.lines || [], [check])
  const shown = useMemo(() => {
    if (view === 'all') return lines
    if (view === 'OK' || view === 'REVISE' || view === 'ERROR') return lines.filter(l => resultOf(l) === view)
    if (view === 'APPROVE') return lines.filter(l => l.can_approve)
    return lines.filter(l => (l.errors || []).includes(view))
  }, [lines, view])
  const pick = (v, n) => (n > 0 ? () => setView(view === v ? 'all' : v) : undefined)

  const openStock = (l) => setDetail({
    kind: 'stock',
    title: `Stock use — ${l.src_rdc} · article ${l.article_number} · ${l.stock_type}`,
    rows: lines.filter(x => x.src_rdc === l.src_rdc && x.article_number === l.article_number && x.stock_type === l.stock_type),
  })
  const openNeed = (l) => setDetail({
    kind: 'need',
    title: `MAJ_CAT need use — store ${l.st_cd} · ${l.maj_cat}`,
    rows: lines.filter(x => x.st_cd === l.st_cd && x.maj_cat === l.maj_cat),
  })

  const revisedAny = (check.revised_rows || 0) > 0
  const cols = useMemo(() => [
    { key: 'row', label: 'Row', align: 'right', w: 50, tip: 'Row of your entry list or file' },
    // YOUR ROW
    { key: 'src_rdc', label: 'SRC RDC', w: 70, band: 'ROW' },
    { key: 'st_cd', label: 'ST_CD', w: 70, band: 'ROW' },
    { key: 'article_number', label: 'Article', w: 120, band: 'ROW',
      tip: 'Click: every row of this list taking this article from this SRC RDC',
      render: r => (r.src_rdc && r.article_number
        ? <button className="text-indigo-700 hover:underline" onClick={() => openStock(r)}>{r.article_number}</button>
        : <span>{r.article_number}</span>) },
    { key: 'maj_cat', label: 'MAJ_CAT', w: 120, band: 'ROW',
      tip: 'From the product master. Click: every row of this list for this store × MAJ_CAT',
      render: r => (r.st_cd && r.maj_cat
        ? <button className="text-indigo-700 hover:underline" onClick={() => openNeed(r)}>{r.maj_cat}</button>
        : <span>{r.maj_cat}</span>) },
    { key: 'stock_type', label: 'Type', w: 60, band: 'ROW' },
    { key: 'alloc_qty', label: 'Qty', align: 'right', w: 70, band: 'ROW', value: qtyVal, render: qtyCell,
      tip: 'The qty this check was run on' },
    ...(revisedAny ? [{ key: 'revised_from', label: 'Revised from', align: 'right', w: 80, band: 'ROW',
      tip: 'The qty first asked, before "Use suggested qty"',
      value: r => (r.revised_from != null && r.revised_from !== '' ? Number(r.revised_from) : null) }] : []),
    // RESULT + SUGGESTED QTY
    { key: 'result', label: 'Result', w: 80, band: 'RES', value: r => RESULT_LABEL[resultOf(r)] || resultOf(r),
      render: r => <ResultCell r={r}/> },
    { key: 'suggested_qty', label: 'Suggested qty', align: 'right', w: 80, band: 'RES',
      tip: 'What can be saved: OK = as asked; Part fits = what fits after every OK row of the list; 0 = nothing fits; blank = fix the row first',
      render: r => (r.suggested_qty == null ? <span/>
        : <span style={{ fontWeight: resultOf(r) === 'REVISE' ? 700 : 400, color: resultOf(r) === 'REVISE' ? C.amber : undefined }}>{n0(r.suggested_qty)}</span>) },
    { key: 'error_text', label: 'Why', w: 340, band: 'RES', value: r => r.error_text || '' },
    { key: 'suggest_text', label: 'Suggestion', w: 300, band: 'RES', value: r => r.suggest_text || '' },
    { key: 'can_approve', label: 'Approver', w: 120, band: 'RES', value: approveText,
      tip: 'Can approve as is = failed only the stock / MAJ_CAT need check: an admin, or a user given "Approve without correction", '
         + 'may save it as it is (Approve & Submit). Correct the row = a data error, never saved until fixed.',
      render: r => (r.status === 'OK' ? <span/>
        : <span style={{ color: r.can_approve ? C.amber : C.red, fontWeight: 600 }}>{approveText(r)}</span>) },
    { key: 'fit_need_left', label: 'Need left for suggestion', align: 'right', w: 90, band: 'RES',
      tip: 'MAJ_CAT need left after every OK row of the list and the suggestions above' },
    { key: 'fit_stock_left', label: 'Stock left for suggestion', align: 'right', w: 90, band: 'RES',
      tip: 'Free stock left after every OK row of the list and the suggestions above' },
    // STOCK AT SRC RDC
    { key: 'stock_free', label: 'MSA free (FNL_Q)', align: 'right', w: 80, band: 'STK',
      tip: 'ARS_MSA_TOTAL FNL_Q at the SRC RDC for this article + type, before this list' },
    { key: 'stock_before', label: 'Free before this row', align: 'right', w: 80, band: 'STK',
      tip: 'MSA free less the earlier OK rows of this list' },
    { key: 'stock_after', label: 'Stock after', align: 'right', w: 80, band: 'STK' },
    // STORE MAJ_CAT NEED
    { key: 'mbq', label: 'MBQ', align: 'right', w: 60, band: 'NEED', tip: 'ARS_GRID_MJ MBQ (100 %) for the store × MAJ_CAT' },
    { key: 'growth_pct', label: 'Growth %', align: 'right', w: 70, band: 'NEED', tip: 'Listing page Grid MBQ Growth %' },
    { key: 'mbq_grown', label: 'MBQ after growth', align: 'right', w: 90, band: 'NEED' },
    { key: 'stk_ttl', label: 'Stock incl. pending', align: 'right', w: 90, band: 'NEED',
      tip: 'ARS_GRID_MJ STK_TTL — store stock + open pending' },
    { key: 'need', label: 'MAJ_CAT need', align: 'right', w: 80, band: 'NEED', tip: 'MBQ after growth − stock incl. pending (0 if below)' },
    { key: 'need_before', label: 'Need left', align: 'right', w: 70, band: 'NEED',
      tip: 'MAJ_CAT need less the earlier OK rows of this list' },
    { key: 'need_after', label: 'Need after', align: 'right', w: 70, band: 'NEED' },
    // PRODUCT MASTER + NOTES
    { key: 'gen_art_number', label: 'GEN_ART', w: 110, band: 'MST' },
    { key: 'clr', label: 'CLR', w: 60, band: 'MST' },
    { key: 'note', label: 'Note', w: 200, band: 'MST', value: r => r.note || '' },
    { key: 'remarks', label: 'Remarks', w: 140, band: 'MST' },
  ], [lines, revisedAny]) // eslint-disable-line react-hooks/exhaustive-deps

  const totals = (rs) => ({ alloc_qty: sumOf(rs, 'alloc_qty'), suggested_qty: sumOf(rs, 'suggested_qty') })
  const tone = check.submitted ? C.green : check.error_rows ? C.amber : C.blue
  const canApply = !!onApply && (check.revise_rows || 0) > 0

  return (
    <div style={{ marginTop: 4, background: C.card, border: `1px solid ${tone}`, borderRadius: 8, padding: 12 }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 10, marginBottom: 8, flexWrap: 'wrap' }}>
        <SearchCheck size={14} color={tone}/>
        <div style={{ flex: 1, fontSize: 10, minWidth: 260 }}>
          <div style={{ fontWeight: 700, color: tone }}>
            {check.submitted
              ? (check.request
                ? `Sent ${(check.sent_rows || 0).toLocaleString()} row(s) as REQ-${check.request}${check.sent_direct ? ' — saved at once, no approval needed' : ' for approval — nothing is saved until it is approved'}. This was their check:`
                : check.approved
                ? `Saved the ${check.ok_rows.toLocaleString()} OK row(s) and ${check.approved.toLocaleString()} row(s) approved without correction (session ${check.session_id}). This was their check:`
                : `Saved the ${check.ok_rows.toLocaleString()} OK row(s) (session ${check.session_id}). This was the check they passed:`)
              : `Check only — nothing saved yet${check.file ? ` (${check.file})` : ''}.`}
          </div>
          <div style={{ color: C.textSub, marginTop: 2 }}>
            Checked {istStamp(check.checked_at)} IST · Growth % {n0(check.growth_pct)} ({check.growth_source}) ·
            need = ROUND(MBQ × growth %) − stock incl. pending (ARS_GRID_MJ) · stock = MSA FNL_Q at the SRC RDC
            {check.msa_typed ? " of the row's type (blank = FRESH)" : ''} — GRT rows: stock not checked ·
            duplicate rows (same SRC RDC + store + article + type) are refused.
          </div>
        </div>
        {!check.submitted && (check.revise_rows || 0) > 0 && (
          <button onClick={canApply ? onApply : undefined} disabled={!canApply}
            title={`Put the suggested qty in the ${n0(check.revise_rows)} "Part fits" row(s) (${n0(check.revise_qty)} of ${n0(check.revise_qty_asked)} pcs) and check again. OK rows keep their qty.`}
            style={{ display: 'flex', alignItems: 'center', gap: 5, fontSize: 10, fontWeight: 700,
                     padding: '6px 12px', borderRadius: 4, border: `1px solid ${C.amber}`,
                     background: canApply ? '#fffbeb' : '#fff', color: canApply ? C.amber : C.textMuted,
                     cursor: canApply ? 'pointer' : 'not-allowed' }}>
            <Wand2 size={12}/> Use suggested qty ({check.revise_rows.toLocaleString()})
          </button>
        )}
        <button onClick={() => downloadErrors(check)} disabled={!check.error_rows}
          title={check.error_rows ? 'Excel of the rows that failed + why + suggested qty — correct and upload again' : 'No errors'}
          style={{ display: 'flex', alignItems: 'center', gap: 5, fontSize: 10, fontWeight: 700,
                   padding: '6px 12px', borderRadius: 4, border: `1px solid ${check.error_rows ? C.red : C.border}`,
                   background: '#fff', color: check.error_rows ? C.red : C.textMuted,
                   cursor: check.error_rows ? 'pointer' : 'not-allowed' }}>
          <Download size={12}/> Download errors ({check.error_rows.toLocaleString()})
        </button>
      </div>
      <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8, marginBottom: 8 }}>
        <Kpi label="Rows checked" value={n0(check.rows)} active={view === 'all'} onClick={() => setView('all')}/>
        <Kpi label="OK rows" value={n0(check.ok_rows)} tone="text-green-700" sub={`${n0(check.ok_qty)} pcs`}
             active={view === 'OK'} onClick={pick('OK', check.ok_rows)}/>
        <Kpi label="Part fits" value={n0(check.revise_rows)} tone="text-amber-600"
             sub={`${n0(check.revise_qty)} of ${n0(check.revise_qty_asked)} pcs fit`}
             tip="Refused for stock / MAJ_CAT need, but a smaller qty fits after every OK row — Use suggested qty"
             active={view === 'REVISE'} onClick={pick('REVISE', check.revise_rows)}/>
        <Kpi label="Nothing fits / fix row" value={n0(check.fail_rows ?? check.error_rows)} tone="text-red-600"
             sub={`${n0(check.fail_qty ?? check.error_qty)} pcs`}
             active={view === 'ERROR'} onClick={pick('ERROR', check.fail_rows ?? check.error_rows)}/>
        {check.error_rows > 0 && (
          <Kpi label="Can approve as is" value={n0(check.approve_rows)} tone="text-amber-700"
               sub={check.may_approve ? `${n0(check.approve_qty)} pcs · you may approve` : `${n0(check.approve_qty)} pcs · admin / approver`}
               tip={'Refused rows that failed only the stock / MAJ_CAT need check — an admin, or a user given "Approve without '
                  + 'correction" on Manual Entry, may save them as they are. The other '
                  + `${n0(check.fix_rows)} error row(s) have a data error and must be corrected.`}
               active={view === 'APPROVE'} onClick={pick('APPROVE', check.approve_rows)}/>
        )}
        <Kpi label="Growth % used" value={`${n0(check.growth_pct)} %`} sub={check.growth_source}
             tip="The Listing page's Grid MBQ Growth % (saved with the last listing run)"/>
      </div>
      {(check.by_error || []).length > 0 && (
        <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6, marginBottom: 8 }}>
          {check.by_error.map(e => (
            <button key={e.code} onClick={pick(e.code, e.rows)}
              style={{ fontSize: 10, padding: '3px 8px', borderRadius: 12, cursor: 'pointer',
                       border: `1px solid ${view === e.code ? C.red : '#fecaca'}`,
                       background: view === e.code ? '#fee2e2' : '#fff', color: C.red }}>
              {e.text} · <b>{n0(e.rows)}</b>
            </button>
          ))}
        </div>
      )}
      {(check.lines_ok_shown < check.ok_rows || check.lines_err_shown < check.error_rows) && (
        <div style={{ fontSize: 10, color: C.amber, marginBottom: 6 }}>
          Big file: the table shows {n0(check.lines_err_shown)} of {n0(check.error_rows)} error rows
          and {n0(check.lines_ok_shown)} of {n0(check.ok_rows)} OK rows (totals above count every row; Submit sends every OK row;
          Approve & Submit also every row that can be approved; Use suggested qty changes every Part fits row).
          {check.lines_err_shown < check.error_rows && ' Download errors has the shown error rows — fix the main reasons above first.'}
        </div>
      )}
      <GhTable id="checkRows" prefsPrefix={PREFS} exportPage={PAGE} rows={shown} columns={cols} bands={CHECK_BANDS}
        defaultHidden={['fit_need_left', 'fit_stock_left']}
        rowKey={r => r.row} totals={totals} maxHeight="55vh" emptyText="No rows" rowClass={rowTone}
        toolbar={<span className="text-xs text-gray-500">
          Rows are taken in list order: an OK row uses up stock and need for the rows after it; a failed row uses nothing.
          GRT rows: MAJ_CAT need only (stock shown, not checked). Duplicate row = same SRC RDC + store + article + type twice — keep one.
          Part fits = the suggested qty still fits after every OK row. Click an article or MAJ_CAT to see every row sharing it.
          Move columns or groups: Columns, or drag a header.
        </span>}/>
      {detail && <UseModal detail={detail} onClose={() => setDetail(null)}/>}
    </div>
  )
}

/* Every row of the list sharing one stock key or one store × MAJ_CAT, in the order they used it. */
function UseModal({ detail, onClose }) {
  useEffect(() => {
    const k = (e) => { if (e.key === 'Escape') onClose() }
    window.addEventListener('keydown', k)
    return () => window.removeEventListener('keydown', k)
  }, [onClose])
  const stock = detail.kind === 'stock'
  const cols = [
    { key: 'row', label: 'Row', align: 'right', w: 50 },
    { key: 'src_rdc', label: 'SRC RDC', w: 70 },
    { key: 'st_cd', label: 'ST_CD', w: 70 },
    { key: 'article_number', label: 'Article', w: 120 },
    { key: 'maj_cat', label: 'MAJ_CAT', w: 110 },
    { key: 'alloc_qty', label: 'Qty', align: 'right', w: 70, value: qtyVal, render: qtyCell },
    { key: 'result', label: 'Result', w: 80, value: r => RESULT_LABEL[resultOf(r)] || resultOf(r),
      render: r => <ResultCell r={r}/> },
    { key: 'suggested_qty', label: 'Suggested qty', align: 'right', w: 80 },
    ...(stock
      ? [{ key: 'stock_before', label: 'Free stock before', align: 'right', w: 100 },
         { key: 'stock_after', label: 'Stock after', align: 'right', w: 80 }]
      : [{ key: 'need_before', label: 'Need left before', align: 'right', w: 100 },
         { key: 'need_after', label: 'Need after', align: 'right', w: 80 }]),
    { key: 'error_text', label: 'Why', w: 320, value: r => r.error_text || '' },
    { key: 'suggest_text', label: 'Suggestion', w: 280, value: r => r.suggest_text || '' },
  ]
  const totals = (rs) => ({ alloc_qty: sumOf(rs, 'alloc_qty'), suggested_qty: sumOf(rs, 'suggested_qty') })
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
        <GhTable id={stock ? 'stockUse' : 'needUse'} prefsPrefix={PREFS} exportPage={PAGE} displayFrom="checkRows"
          rows={detail.rows} columns={cols} rowKey={r => r.row} totals={totals} maxHeight="70vh"
          emptyText="No rows" defaultSort={{ key: 'row', dir: 'asc' }} rowClass={rowTone}/>
      </div>
    </div>
  )
}
