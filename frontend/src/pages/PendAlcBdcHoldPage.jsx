/**
 * PendAlcBdcHoldPage — Pending Allocation › BDC Hold (2026-11-23).
 *
 * The three tables Generate BDC obeys, kept here instead of by hand:
 *   Store × MAJ_CAT   ARS_DIVISION_DELETE_ON_MAJ_CAT_BDC (STORE, MAJ_CAT)
 *   Store × division  ARS_DIVISION_DELETE_BDC            (STORE, DIV)
 *   Article hold      ARS_HOLD_ARTICLE_BDC               (GEN_ART_NUMBER, CLR)
 *   Separate BDC      ARS_SEPARATE_BDC_MAJ_CAT           (STORE, MAJ_CAT) — 2026-11-26, NOT a hold: the
 *                     MAJ_CAT (liquid / damage-prone) is sent in a BDC of its own, per SRC RDC
 * STORE = ALL = every store. Each rule is permanent or for a period (from / to): it holds
 * only while today is inside it (ACTIVE); UPCOMING / EXPIRED rules hold nothing.
 * Add / change period / delete need the page's Add / Edit / Delete rights; every change is
 * in the history. Upload (2026-11-24): an Excel / CSV file of rules (Template / Current rules
 * as template), every row checked first (ADD / UPDATE PERIOD / ALREADY THERE / NO CHANGE / ERROR)
 * — needs Upload holds (+ Edit to give rules already there the file's period). Gap report = the open pending (IS_CLOSED = 0) the active rules hold:
 * HELD NOW (Generate BDC leaves it out) or IN OPEN BDC (sent before the hold). From it (2026-12-16): the
 * ticked rows — none ticked = every held row shown — go to Adhoc Close: straight away (checked, remarks asked)
 * or as a ready-filled file for Adhoc Close › Bulk upload. Rows in an open BDC are left out.
 * Backend: app/services/bdc_hold_service.py · spec: docs/manual/pendalc.md › 5a.
 */
import { useState, useEffect, useCallback, useMemo, useRef } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { pendAlcAPI } from '@/services/api'
import useAuthStore from '@/store/authStore'
import { fmtDate, fmtDateTime, todayIst } from '@/utils/istTime'
import { GhTable, Kpi, Fig, saveBlob } from '@/components/reports/GhTable'
import { passColumn, matchGlobal } from '@/components/facons/ColumnFilter'
import toast from 'react-hot-toast'
import * as XLSX from 'xlsx'
import { promptDialog, confirmDialog } from '@/components/ui/ConfirmDialog'
import MultiPick from '@/components/ui/MultiPick'
import { ShieldOff, RefreshCw, Plus, Trash2, CalendarClock, X, AlertTriangle, FileDown, History, Upload, FileSpreadsheet, Loader2, XCircle } from 'lucide-react'

const PAGE = 'PAGE_PEND_BDC_HOLD'
const PREFS = 'pendAlcBdcHold.table.'
const ADHOC_PAGE = 'PAGE_PEND_ADHOC_CLOSE'      // closing pending is this page's right, wherever it is done
const KINDS = {
  STORE_MAJCAT: { label: 'Store × MAJ_CAT', short: 'store × MAJ_CAT', k1: 'STORE', k2: 'MAJ_CAT', table: 'ARS_DIVISION_DELETE_ON_MAJ_CAT_BDC',
                  what: 'Generate BDC sends nothing of the MAJ_CAT to the store (ALL = every store)' },
  DIV_DELETE:   { label: 'Store × division', short: 'division delete', k1: 'STORE', k2: 'DIV', table: 'ARS_DIVISION_DELETE_BDC',
                  what: "Generate BDC sends nothing of the division's MAJ_CATs to the store (division from ARS_MSA_GEN_ART; ALL = every store)" },
  ARTICLE_HOLD: { label: 'Article hold', short: 'article hold', k1: 'GEN_ART', k2: 'CLR', table: 'ARS_HOLD_ARTICLE_BDC',
                  what: 'Generate BDC sends the article colour to no store' },
  // not a hold (2026-11-26): the MAJ_CAT is sent, in a BDC of its own
  SEPARATE_BDC: { label: 'Separate BDC', short: 'separate BDC', k1: 'STORE', k2: 'MAJ_CAT', table: 'ARS_SEPARATE_BDC_MAJ_CAT', separate: true,
                  what: 'Not a hold — Generate BDC sends the MAJ_CAT (liquid / damage-prone) in a BDC of its own: per SRC RDC a second BDC NO and file, FRESH and GRT (ALL = every store)' },
}
const ruleWord = (K) => (K.separate ? 'rule' : 'hold')
const STATUS_TONE = {
  ACTIVE: 'bg-green-50 text-green-700', UPCOMING: 'bg-sky-50 text-sky-700', EXPIRED: 'bg-gray-100 text-gray-500',
  'HELD NOW': 'bg-amber-50 text-amber-800', 'IN OPEN BDC': 'bg-sky-50 text-sky-700', PENDING: 'bg-amber-50 text-amber-800',
  // upload check (what saving the file does with each row)
  ADD: 'bg-green-50 text-green-700', 'UPDATE PERIOD': 'bg-indigo-50 text-indigo-700', 'ALREADY THERE': 'bg-gray-100 text-gray-600',
  'NO CHANGE': 'bg-gray-100 text-gray-500', ERROR: 'bg-red-50 text-red-700',
}
const n0 = (v) => Math.round(v || 0).toLocaleString('en-IN')
const badge = (t) => <span className={`px-1.5 py-0.5 rounded text-[9px] font-bold ${STATUS_TONE[t] || 'bg-gray-50 text-gray-600'}`}>{t}</span>
const dshow = (v) => (v ? fmtDate(v, { fallback: '' }) : '')
const periodText = (f, t) => (!f && !t ? 'Permanent' : `${f ? dshow(f) : 'now'} → ${t ? dshow(t) : 'no end'}`)
const btn = 'inline-flex items-center gap-1 px-3 py-1 rounded border border-gray-200 bg-white text-gray-600 font-bold text-[10px] hover:border-indigo-300 disabled:opacity-50'

// rows a GhTable shows after its column filters + search (for tick-all and chip counts — filters cascade)
function useShown(rows, cols, filters, search) {
  return useMemo(() => {
    const val = (c, r) => (c.value ? c.value(r) : r[c.key])
    const fc = cols.filter(c => !c.nofilter)
    let out = (rows || []).filter(r => fc.every(c => passColumn(filters[c.key], val(c, r))))
    if (search.trim()) out = out.filter(r => matchGlobal(search, fc.map(c => val(c, r))))
    return out
  }, [rows, cols, filters, search])
}

// ── period picker: Permanent or From – To ─────────────────────────────────
function PeriodInput({ value, onChange, disabled }) {
  const today = todayIst()
  return (
    <div className="flex flex-wrap items-center gap-2" role="group" aria-label="Hold period">
      <label className="inline-flex items-center gap-1 text-[11px]">
        <input type="radio" checked={value.mode === 'PERM'} onChange={() => onChange({ ...value, mode: 'PERM' })} disabled={disabled} />
        Permanent
      </label>
      <label className="inline-flex items-center gap-1 text-[11px]">
        <input type="radio" checked={value.mode === 'PERIOD'} onChange={() => onChange({ ...value, mode: 'PERIOD', from: value.from || today })} disabled={disabled} />
        For a period
      </label>
      {value.mode === 'PERIOD' && (
        <>
          <label className="text-[10px] text-gray-500">From
            <input type="date" value={value.from || ''} onChange={e => onChange({ ...value, from: e.target.value })} disabled={disabled}
              className="ml-1 text-[11px] px-1.5 py-0.5 border border-gray-200 rounded" />
          </label>
          <label className="text-[10px] text-gray-500">To
            <input type="date" value={value.to || ''} min={value.from || today} onChange={e => onChange({ ...value, to: e.target.value })} disabled={disabled}
              className="ml-1 text-[11px] px-1.5 py-0.5 border border-gray-200 rounded" />
          </label>
          <span className="text-[10px] text-gray-400">blank To = no end</span>
        </>
      )}
    </div>
  )
}
const periodBody = (p) => (p.mode === 'PERM' ? { valid_from: null, valid_to: null } : { valid_from: p.from || null, valid_to: p.to || null })

// ── upload: template, reading the file, the check window ──────────────────
// file columns: the table's own names first, then names people use for them
const FILE_COLS = {
  STORE: ['STORE', 'ST_CD', 'STORE_CODE', 'ST_CODE'],
  MAJ_CAT: ['MAJ_CAT', 'MAJCAT', 'MAJOR_CATEGORY'],
  DIV: ['DIV', 'DIVISION'],
  GEN_ART: ['GEN_ART_NUMBER', 'GEN_ART', 'GEN_ARTICLE', 'GENERIC_ARTICLE'],
  CLR: ['CLR', 'COLOR', 'COLOUR'],
  FROM: ['VALID_FROM', 'FROM', 'FROM_DATE'],
  TO: ['VALID_TO', 'TO', 'TO_DATE'],
  NOTE: ['NOTE', 'NOTES', 'REMARKS', 'REMARK', 'REASON'],
}
const FILE_KEYS = { STORE_MAJCAT: ['STORE', 'MAJ_CAT'], DIV_DELETE: ['STORE', 'DIV'], ARTICLE_HOLD: ['GEN_ART', 'CLR'], SEPARATE_BDC: ['STORE', 'MAJ_CAT'] }
const TEMPLATE_HEAD = { STORE_MAJCAT: ['STORE', 'MAJ_CAT'], DIV_DELETE: ['STORE', 'DIV'], ARTICLE_HOLD: ['GEN_ART_NUMBER', 'CLR'], SEPARATE_BDC: ['STORE', 'MAJ_CAT'] }
// the template's first sheet: Store × MAJ_CAT and Separate BDC files have the same columns, so the sheet name tells them apart
const SHEET_OF = (kind) => (KINDS[kind]?.separate ? 'Separate BDC' : 'Holds')
const pad2 = (n) => String(n).padStart(2, '0')
// an Excel / CSV date cell → 'YYYY-MM-DD' ('' blank, null unreadable)
const cellDate = (v) => {
  if (v == null || v === '') return ''
  if (v instanceof Date && !Number.isNaN(v.getTime())) return `${v.getFullYear()}-${pad2(v.getMonth() + 1)}-${pad2(v.getDate())}`
  if (typeof v === 'number') { const p = XLSX.SSF.parse_date_code(v); return p ? `${p.y}-${pad2(p.m)}-${pad2(p.d)}` : null }
  const t = String(v).trim()
  if (!t) return ''
  let m = /^(\d{4})-(\d{1,2})-(\d{1,2})/.exec(t)
  if (m) return `${m[1]}-${pad2(m[2])}-${pad2(m[3])}`
  m = /^(\d{1,2})[-/.](\d{1,2})[-/.](\d{4})$/.exec(t)           // DD-MM-YYYY, as the app shows dates
  if (m) return `${m[3]}-${pad2(m[2])}-${pad2(m[1])}`
  return null
}
const headOf = (row) => (row || []).map(h => String(h ?? '').trim().toUpperCase().replace(/[\s.]+/g, '_'))
const colAt = (head, key) => head.findIndex(h => FILE_COLS[key].includes(h))

// the file → [{ row, k1, k2, valid_from, valid_to, note }] (first sheet with the table's two key columns)
async function readHoldFile(f, kind) {
  const isCsv = /\.(csv|txt)$/i.test(f.name)
  // CSV: no guessing of dates / numbers (05-11-2026 stays DD-MM-YYYY, long GEN_ARTs stay whole)
  const wb = XLSX.read(await f.arrayBuffer(), { type: 'array', cellDates: true, raw: isCsv })
  const [c1, c2] = FILE_KEYS[kind]
  const wrong = KINDS[kind]?.separate ? 'Holds' : 'Separate BDC'      // a template / current-rules file of the other list
  if (kind !== 'DIV_DELETE' && kind !== 'ARTICLE_HOLD' && wb.SheetNames[0] === wrong) {
    throw new Error(wrong === 'Holds' ? `${f.name} is a BDC Hold file (sheet Holds) — upload it on its own tab; Separate BDC files have the sheet 'Separate BDC'`
      : `${f.name} is a Separate BDC file (sheet 'Separate BDC') — open the Separate BDC tab to upload it`)
  }
  for (const name of wb.SheetNames) {
    const rows = XLSX.utils.sheet_to_json(wb.Sheets[name], { header: 1, defval: '', raw: true })
    const head = headOf(rows[0])
    const i1 = colAt(head, c1), i2 = colAt(head, c2)
    if (i1 < 0 || i2 < 0) continue
    const fi = colAt(head, 'FROM'), ti = colAt(head, 'TO'), ni = colAt(head, 'NOTE')
    const out = []
    rows.slice(1).forEach((r, i) => {
      const txt = (j) => (j >= 0 ? String(r[j] ?? '').trim() : '')
      const vf = fi >= 0 ? r[fi] : '', vt = ti >= 0 ? r[ti] : ''
      if (!txt(i1) && !txt(i2) && !txt(fi) && !txt(ti) && !txt(ni)) return       // blank row
      const d1 = cellDate(vf), d2 = cellDate(vt)
      out.push({ row: i + 2, k1: txt(i1), k2: txt(i2), note: txt(ni),
        valid_from: d1 === null ? String(vf) : d1, valid_to: d2 === null ? String(vt) : d2 })   // unreadable → sent as typed, the check says so
    })
    return { name: f.name, sheet: name, rows: out }
  }
  // another table's file?
  const other = Object.keys(FILE_KEYS).find(k => k !== kind && wb.SheetNames.some(n => {
    const h = headOf(XLSX.utils.sheet_to_json(wb.Sheets[n], { header: 1, defval: '', raw: true })[0])
    return FILE_KEYS[k].every(c => colAt(h, c) >= 0)
  }))
  throw new Error(other ? `${f.name} has ${TEMPLATE_HEAD[other].join(' / ')} columns — that is a ${KINDS[other].label} file: open that tab to upload it`
    : `${f.name} has no ${TEMPLATE_HEAD[kind].join(' / ')} columns — download the template`)
}

// Template (blank) or Current rules (the rules now, to change periods and upload again)
function downloadHoldTemplate(kind, { rules, valueOpts } = {}) {
  const K = KINDS[kind]
  const [h1, h2] = TEMPLATE_HEAD[kind]
  const data = (rules || []).map(r => [r.k1, r.k2, r.valid_from || '', r.valid_to || '', r.note || ''])
  const ws = XLSX.utils.aoa_to_sheet([[h1, h2, 'VALID_FROM', 'VALID_TO', 'NOTE'], ...data])
  ws['!cols'] = [{ wch: 16 }, { wch: 24 }, { wch: 12 }, { wch: 12 }, { wch: 50 }]
  const storeKeyed = K.k1 === 'STORE'
  const how = [
    ['COLUMN', 'WHAT TO PUT', 'EXAMPLE'],
    ...(storeKeyed ? [['STORE', 'Store code, or ALL = every store (new stores too). Must be in the store master.', 'HB06  /  ALL']] : []),
    ...(kind === 'STORE_MAJCAT' ? [['MAJ_CAT', 'The MAJ_CAT Generate BDC must not send to the store', 'L_DUFFLE']] : []),
    ...(kind === 'DIV_DELETE' ? [['DIV', "The division — every MAJ_CAT of it (division from ARS_MSA_GEN_ART)", 'KIDS']] : []),
    ...(kind === 'ARTICLE_HOLD' ? [['GEN_ART_NUMBER', 'Generic article — held for every store', '1130141797'], ['CLR', 'Colour of the generic article', 'RED']] : []),
    ...(kind === 'SEPARATE_BDC' ? [['MAJ_CAT', 'The MAJ_CAT Generate BDC sends in a separate BDC (its own BDC NO and file per SRC RDC) — liquid / damage-prone stock', 'HAND WASH']] : []),
    ['VALID_FROM', `First day the ${ruleWord(K)} applies. Blank = from today. YYYY-MM-DD, DD-MM-YYYY or an Excel date.`, '2026-12-01'],
    ['VALID_TO', `Last day the ${ruleWord(K)} applies (included). Blank = no end.`, '2026-12-31'],
    ['NOTE', 'Why (optional). Blank = the note given in the upload window.', K.separate ? 'liquid - leaks in transit' : 'festival stock'],
    [],
    ['Both dates blank', 'The row takes the period chosen in the upload window (Permanent unless you change it).', ''],
    ['One rule per row', 'The same rule twice in the file is an error. Every row is checked and shown before anything is saved.', ''],
    ['Rules already there', "Left as they are — unless 'Rules already there take the file's period' is ticked (needs Edit). " +
      "Use 'Current rules' to download today's rules, change their dates and upload them back.", ''],
  ]
  const wh = XLSX.utils.aoa_to_sheet(how)
  wh['!cols'] = [{ wch: 18 }, { wch: 100 }, { wch: 16 }]
  const wb = XLSX.utils.book_new()
  XLSX.utils.book_append_sheet(wb, ws, SHEET_OF(kind))
  XLSX.utils.book_append_sheet(wb, wh, 'How to fill')
  if (storeKeyed && valueOpts?.length) {      // the values ARS knows, for spelling
    const vl = XLSX.utils.aoa_to_sheet([[h2, 'OPEN PENDING LINES', 'UNITS', 'STORES'], ...valueOpts.map(o => [o.value, o.lines, Math.round(o.units), o.stores])])
    vl['!cols'] = [{ wch: 24 }, { wch: 20 }, { wch: 12 }, { wch: 10 }]
    XLSX.utils.book_append_sheet(wb, vl, `${h2} list`)
  }
  XLSX.writeFile(wb, rules ? `BDC_Hold_${kind}_rules_${todayIst()}.xlsx` : `BDC_Hold_${kind}_template.xlsx`)
}

function Dialog({ title, onClose, children, foot, z = 'z-[70]' }) {
  return (
    <div className={`fixed inset-0 ${z} bg-black/30 flex items-center justify-center p-4`} role="dialog" aria-modal="true">
      <div className="bg-white rounded-lg shadow-2xl w-full max-w-6xl max-h-[92vh] flex flex-col">
        <div className="flex items-center px-4 py-2.5 border-b border-gray-100">
          <span className="font-extrabold text-gray-800 text-[12px] flex items-center gap-1">{title}</span>
          <button onClick={onClose} className="ml-auto" aria-label="Close"><X size={15} className="text-gray-400" /></button>
        </div>
        <div className="px-4 py-3 overflow-auto text-[11px] space-y-2">{children}</div>
        {foot && <div className="flex justify-end items-center gap-2 px-4 py-2.5 border-t border-gray-100">{foot}</div>}
      </div>
    </div>
  )
}

const OUTCOMES = ['ADD', 'UPDATE PERIOD', 'ALREADY THERE', 'NO CHANGE', 'ERROR']

function UploadWindow({ kind, acc, rules, valueOpts, onClose, onSaved }) {
  const K = KINDS[kind]
  const storeKeyed = K.k1 === 'STORE'
  const [file, setFile] = useState(null)            // { name, sheet, rows }
  const [reading, setReading] = useState(false)
  const [period, setPeriod] = useState({ mode: 'PERM', from: '', to: '' })
  const [note, setNote] = useState('')
  const [updateExisting, setUpdateExisting] = useState(false)
  const [plan, setPlan] = useState(null)             // the check: { rows, counts, warnings }
  const [checking, setChecking] = useState(false)
  const [err, setErr] = useState('')
  const [busy, setBusy] = useState(false)
  const [outF, setOutF] = useState('')
  const [filters, setFilters] = useState({})
  const [search, setSearch] = useState('')
  const [lines, setLines] = useState(null)           // { k1, k2 } — the open pending a row would hold
  const seq = useRef(0)
  const pb = periodBody(period)

  const pick = async (f) => {
    if (!f) return
    setReading(true); setPlan(null); setErr(''); setFile(null)
    try {
      const got = await readHoldFile(f, kind)
      if (!got.rows.length) throw new Error(`${f.name}: no rows under the header`)
      setFile(got)
    } catch (e) {
      setErr(e.message || `Could not read ${f.name}`)
    } finally { setReading(false) }
  }
  // check again whenever the file or a choice that changes the outcome changes
  useEffect(() => {
    if (!file) return
    const my = ++seq.current
    setChecking(true); setErr('')
    pendAlcAPI.holdUploadCheck({ kind, rows: file.rows, ...pb, update_existing: updateExisting })
      .then(({ data }) => { if (my === seq.current) setPlan(data) })
      .catch(e => { if (my === seq.current) { setPlan(null); setErr(e.response?.data?.detail || 'Check failed') } })
      .finally(() => { if (my === seq.current) setChecking(false) })
  }, [file, period.mode, period.from, period.to, updateExisting])   // eslint-disable-line react-hooks/exhaustive-deps

  const prow = plan?.rows || []
  const cols = useMemo(() => [
    { key: 'row', label: 'ROW', align: 'right', tip: "The file's row (header = row 1)" },
    { key: 'outcome', label: 'ON SAVE', tip: 'ADD = new rule · UPDATE PERIOD = a rule already there takes the row\'s period · ALREADY THERE / NO CHANGE = left as it is · ERROR = not saved (see WHY)',
      render: r => badge(r.outcome) },
    { key: 'why', label: 'WHY', wrap: true, tip: 'Why the row is an error or left as it is',
      render: r => <span className={r.outcome === 'ERROR' ? 'text-red-700 font-semibold' : 'text-gray-500'}>{r.why}</span> },
    { key: 'k1', label: K.k1, tip: storeKeyed ? 'The store — ALL = every store' : 'Generic article',
      render: r => (r.k1 === 'ALL' ? <span className="px-1.5 py-0.5 rounded text-[9px] font-bold bg-indigo-600 text-white">ALL STORES</span>
        : <span className="font-mono font-bold">{r.k1}</span>) },
    ...(storeKeyed ? [{ key: 'st_nm', label: 'STORE NAME', tip: 'Store name in the store master' }] : []),
    { key: 'k2', label: K.k2, render: r => <span className="font-mono">{r.k2}</span> },
    { key: 'period', label: 'PERIOD', tip: "The period saved: the row's own dates, or the window's period when both are blank", value: r => periodText(r.valid_from, r.valid_to) },
    { key: 'now', label: 'NOW', tip: 'The rule as it is today (blank = not a rule yet)', value: r => (r.is_rule ? periodText(r.now_from, r.now_to) : '') },
    ...(storeKeyed ? [{ key: 'stores', label: 'STORES', align: 'right', tip: 'Stores with open pending the rule covers now — click for the lines',
      render: r => (r.stores > 0 ? <button onClick={() => setLines({ k1: r.k1, k2: r.k2 })} className="text-indigo-700 hover:underline tabular-nums"><Fig v={r.stores} /></button> : <Fig v={0} />) }] : []),
    { key: 'lines', label: 'PENDING LINES', align: 'right', tip: 'Open pending lines (store × article) the rule covers now — click for them',
      render: r => (r.lines > 0 ? <button onClick={() => setLines({ k1: r.k1, k2: r.k2 })} className="text-indigo-700 hover:underline tabular-nums"><Fig v={r.lines} /></button> : <Fig v={0} />) },
    { key: 'units', label: 'PENDING UNITS', align: 'right', tip: 'Open pending units the rule covers now (IS_CLOSED = 0; some may already be in an open BDC)' },
    { key: 'warn', label: 'WARNING', wrap: true, tip: 'Saved, but worth a look', render: r => <span className="text-amber-800">{r.warn}</span> },
    { key: 'note', label: 'NOTE', wrap: true, tip: "The row's note (blank = the window's note)" },
  ], [kind])   // eslint-disable-line react-hooks/exhaustive-deps
  const pass = useShown(prow, cols, filters, search)
  const shown = prow.filter(r => !outF || r.outcome === outF)
  const n = plan?.counts || {}
  const adds = n.ADD || 0, ups = n['UPDATE PERIOD'] || 0
  const chip = (k) => {
    const c = k ? pass.filter(r => r.outcome === k).length : pass.length
    if (k && !c && outF !== k) return null
    return (
      <button key={k || 'all'} onClick={() => setOutF(k)}
        className={`px-2.5 py-1 rounded-full text-[10px] font-bold border ${outF === k ? 'bg-indigo-600 text-white border-indigo-600'
          : k === 'ERROR' ? 'bg-red-50 text-red-700 border-red-200' : 'bg-white text-gray-700 border-gray-200 hover:border-indigo-300'}`}>
        {k || 'ALL ROWS'} · {c.toLocaleString('en-IN')}
      </button>
    )
  }

  const save = async () => {
    const units = prow.filter(r => r.outcome === 'ADD' || r.outcome === 'UPDATE PERIOD').reduce((s, r) => s + (r.units || 0), 0)
    const ok = await confirmDialog({
      title: `Save ${file.name}?`,
      subtitle: [adds ? `${adds} rule${adds === 1 ? '' : 's'} added` : '', ups ? `${ups} period${ups === 1 ? '' : 's'} changed` : ''].filter(Boolean).join(' · '),
      bullets: [
        K.separate
          ? (units ? `They cover ${n0(units)} open pending units now — Generate BDC sends them in a separate BDC while each rule is active` : 'They cover no open pending now — they apply as soon as pending comes')
          : (units ? `They cover ${n0(units)} open pending units now — Generate BDC leaves the held ones out while each rule is active` : 'They cover no open pending now — they hold as soon as pending comes'),
        n.ERROR ? `${n.ERROR} row${n.ERROR === 1 ? '' : 's'} with errors are NOT saved` : '',
        n['ALREADY THERE'] ? `${n['ALREADY THERE']} rule${n['ALREADY THERE'] === 1 ? '' : 's'} already there are left as they are` : '',
        n['NO CHANGE'] ? `${n['NO CHANGE']} rule${n['NO CHANGE'] === 1 ? '' : 's'} already have this period` : '',
      ].filter(Boolean),
      footnote: `Each change is in History as UPLOAD · ${file.name}.`,
      confirmLabel: 'Save',
    })
    if (!ok) return
    setBusy(true)
    try {
      const { data } = await pendAlcAPI.holdUploadApply({ kind, rows: file.rows, ...pb, note, update_existing: updateExisting, file_name: file.name })
      toast.success(`${file.name}: ${data.added} rule(s) added${data.updated ? ` · ${data.updated} period(s) changed` : ''}${data.errors ? ` · ${data.errors} error row(s) skipped` : ''}`, { duration: 8000 })
      onSaved(); onClose()
    } catch (e) {
      toast.error(e.response?.data?.detail || 'Save failed')
    } finally { setBusy(false) }
  }

  return (
    <Dialog title={<><Upload size={13} /> Upload {K.label} {ruleWord(K)}s <span className="font-normal text-gray-400 text-[10px] ml-1">{K.table}</span></>} onClose={onClose}
      foot={<>
        {plan && <span className="mr-auto text-[10px] text-gray-500">{prow.length} row(s) read{plan.warnings ? ` · ${plan.warnings} with a warning` : ''}</span>}
        <button onClick={onClose} className={btn}>Cancel</button>
        <button onClick={save} disabled={busy || checking || !plan || !(adds + ups)}
          className="inline-flex items-center gap-1 px-3 py-1 rounded bg-indigo-600 text-white font-bold text-[10px] disabled:opacity-50">
          {busy ? <Loader2 size={11} className="animate-spin" /> : <Upload size={11} />}
          {plan && adds + ups ? `Save — ${[adds ? `add ${adds}` : '', ups ? `change ${ups}` : ''].filter(Boolean).join(', ')}` : 'Save'}
        </button>
      </>}>
      <div className="flex flex-wrap items-center gap-2">
        <label className="inline-flex items-center gap-1 px-3 py-1 rounded bg-indigo-600 text-white font-bold text-[10px] cursor-pointer">
          <FileSpreadsheet size={11} /> {file ? 'Choose another file' : 'Choose file'}
          <input type="file" accept=".xlsx,.xls,.csv" className="hidden" onChange={e => { pick(e.target.files?.[0]); e.target.value = '' }} />
        </label>
        <button onClick={() => downloadHoldTemplate(kind, { valueOpts })} className={btn} title="Blank file with the columns and a How to fill sheet"><FileDown size={11} /> Template</button>
        <button onClick={() => downloadHoldTemplate(kind, { rules, valueOpts })} disabled={!rules?.length} className={btn}
          title="Today's rules in the template's columns — change dates and upload back (tick 'Rules already there take the file's period')">
          <FileDown size={11} /> Current rules ({(rules || []).length})</button>
        {reading && <span className="text-gray-500 inline-flex items-center gap-1"><Loader2 size={11} className="animate-spin" /> reading…</span>}
        {file && <span className="text-gray-700"><b>{file.name}</b> · sheet {file.sheet} · {file.rows.length} row(s)</span>}
      </div>
      <div className="text-[10px] text-gray-500">
        Columns: <b>{TEMPLATE_HEAD[kind][0]}</b>{storeKeyed ? ' (or ALL)' : ''}, <b>{TEMPLATE_HEAD[kind][1]}</b>; optional <b>VALID_FROM</b>, <b>VALID_TO</b> (YYYY-MM-DD, DD-MM-YYYY or an Excel date), <b>NOTE</b>.
        The first sheet with these columns is read; every row is checked before anything is saved.
      </div>
      <div className="p-2 rounded border border-gray-200 bg-slate-50 flex flex-wrap items-center gap-x-4 gap-y-2">
        <span className="text-[10px] font-bold text-gray-600">Rows with no dates:</span>
        <PeriodInput value={period} onChange={setPeriod} disabled={busy} />
        <input value={note} onChange={e => setNote(e.target.value)} disabled={busy} placeholder="Note for rows with no note (optional)"
          aria-label="Note for rows with no note" className="w-64 text-[11px] px-2 py-1 border border-gray-200 rounded" />
        <label className={`inline-flex items-center gap-1 text-[11px] ${acc.edit ? '' : 'opacity-50'}`}
          title={acc.edit ? 'Rules already in the table take the period in the file (UPDATE PERIOD); otherwise they are left as they are'
            : 'Needs the BDC Hold Edit right (Settings › Roles)'}>
          <input type="checkbox" checked={updateExisting} disabled={!acc.edit || busy} onChange={e => setUpdateExisting(e.target.checked)} className="accent-indigo-600" />
          Rules already there take the file&apos;s period
        </label>
      </div>
      {err && <div className="flex items-start gap-1.5 text-red-700 font-semibold"><AlertTriangle size={12} className="shrink-0 mt-0.5" /> {err}</div>}
      {checking && <div className="text-gray-500 inline-flex items-center gap-1"><Loader2 size={11} className="animate-spin" /> Checking {file?.rows.length} row(s)…</div>}
      {plan && !checking && (
        <>
          <div className="flex flex-wrap items-center gap-1.5">
            {chip('')}{OUTCOMES.map(chip)}
            {n.ERROR > 0 && <span className="text-[10px] text-red-700">Rows with errors are not saved — fix the file and choose it again, or save the rest.</span>}
          </div>
          <GhTable id="upload_check" displayFrom={`rules_${kind}`} prefsPrefix={PREFS} exportPage={PAGE} csvName={`BDC_Hold_${kind}_upload_check`}
            rows={shown} columns={cols} rowKey={r => r.row} stickyFirst wrapHeader maxHeight="46vh"
            filters={filters} onFilters={setFilters} search={search} onSearch={setSearch}
            rowClass={r => (r.outcome === 'ERROR' ? 'bg-red-50/60' : r.outcome === 'ADD' ? '' : r.outcome === 'UPDATE PERIOD' ? 'bg-indigo-50/40' : 'text-gray-400')}
            totals={sh => ({ lines: sh.reduce((s, r) => s + r.lines, 0), units: sh.reduce((s, r) => s + r.units, 0) })}
            emptyText={prow.length ? 'No rows match these filters' : 'No rows'} />
        </>
      )}
      {lines && (
        <Dialog z="z-[80]" title={<>Open pending: {K.short} · {lines.k1 === 'ALL' ? 'ALL STORES' : lines.k1} · {lines.k2}</>} onClose={() => setLines(null)}>
          <GapTab focus={{ kind, k1: lines.k1, k2: lines.k2, pending: true }} />
        </Dialog>
      )}
    </Dialog>
  )
}

// ── one hold table: add form, rules, change period / delete ───────────────
function RulesTab({ kind, onGap, onChanged }) {
  const K = KINDS[kind]
  const can = useAuthStore(s => s.can)
  const acc = { create: can(PAGE, 'CREATE'), edit: can(PAGE, 'EDIT'), del: can(PAGE, 'DELETE'), exp: can(PAGE, 'EXPORT'), upload: can(PAGE, 'UPLOAD') }
  const [rows, setRows] = useState(null)
  const [loading, setLoading] = useState(false)
  const [sel, setSel] = useState(() => new Set())
  const [filters, setFilters] = useState({})
  const [search, setSearch] = useState('')
  const [statusF, setStatusF] = useState('')
  const [busy, setBusy] = useState(false)
  // add form
  const [stores, setStores] = useState('')
  const [allStores, setAllStores] = useState(!!K.separate)     // a Separate BDC MAJ_CAT is usually for every store
  const [values, setValues] = useState('')          // typed / pasted values (or GEN_ART CLR lines)
  const [picked, setPicked] = useState([])          // MAJ_CATs / divisions ticked in the list
  const [valueOpts, setValueOpts] = useState(null)  // [{ value, lines, units, stores }] — the open pending each has now
  const [period, setPeriod] = useState({ mode: 'PERM', from: '', to: '' })
  const [note, setNote] = useState('')
  const [lastAdd, setLastAdd] = useState(null)
  const [upOpen, setUpOpen] = useState(false)       // upload window
  // change period
  const [editOpen, setEditOpen] = useState(false)
  const [editPeriod, setEditPeriod] = useState({ mode: 'PERM', from: '', to: '' })
  const [editNote, setEditNote] = useState('')

  const load = useCallback(async () => {
    setLoading(true)
    try {
      const { data } = await pendAlcAPI.holdRules(kind)
      setRows((data?.data || []).map(r => ({ ...r, _key: `${r.k1}|${r.k2}` })))
    } catch (e) {
      toast.error(e.response?.data?.detail || 'Could not read the rules')
      setRows([])
    } finally { setLoading(false) }
  }, [kind])
  useEffect(() => { load(); setSel(new Set()) }, [load])
  const storeKeyed = K.k1 === 'STORE'
  useEffect(() => {          // MAJ_CAT / division choices with the open pending each has now
    if (!storeKeyed || !(acc.create || acc.upload)) return undefined
    let live = true
    pendAlcAPI.holdValues(kind).then(({ data }) => { if (live) setValueOpts(data?.data || []) }).catch(() => { if (live) setValueOpts([]) })
    return () => { live = false }
  }, [kind])   // eslint-disable-line react-hooks/exhaustive-deps
  const typedVals = values.split(/[\n,;\t]+/).map(s => s.trim().toUpperCase()).filter(Boolean)
  const addVals = storeKeyed ? [...new Set([...picked, ...typedVals])] : []

  const keyOf = (r) => r._key
  const shownRef = useRef([])        // the rules the table shows — the TICK header works on these
  const byStatus = useMemo(() => (rows || []).filter(r => !statusF || r.status === statusF), [rows, statusF])
  const cols = useMemo(() => [
    { key: '_sel', label: 'TICK', nofilter: true, noexport: true, tip: 'Tick rules to change their period or delete them',
      head: <TickHead rowsRef={shownRef} sel={sel} setSel={setSel} keyOf={keyOf} />,
      render: r => <input type="checkbox" checked={sel.has(r._key)} onChange={() => setSel(p => { const s = new Set(p); s.has(r._key) ? s.delete(r._key) : s.add(r._key); return s })}
        aria-label={`Tick ${r.k1} ${r.k2}`} className="accent-indigo-600" /> },
    { key: 'k1', label: K.k1, tip: storeKeyed ? 'The store — ALL = every store' : 'Generic article',
      render: r => (r.k1 === 'ALL' ? <span className="px-1.5 py-0.5 rounded text-[9px] font-bold bg-indigo-600 text-white">ALL STORES</span>
        : <span className="font-mono font-bold">{r.k1}</span>) },
    ...(storeKeyed ? [{ key: 'st_nm', label: 'STORE NAME', tip: 'Store name in the store master' }] : []),
    { key: 'k2', label: K.k2, tip: kind === 'ARTICLE_HOLD' ? 'Colour' : K.separate ? 'The MAJ_CAT sent in a separate BDC' : `The ${K.k2} held`, render: r => <span className="font-mono">{r.k2}</span> },
    { key: 'status', label: 'STATUS', tip: K.separate ? 'ACTIVE = applies today · UPCOMING = its period has not started · EXPIRED = its period is over (the MAJ_CAT goes in the main BDC again; delete it or give it a new period)'
      : 'ACTIVE = holds today · UPCOMING = its period has not started · EXPIRED = its period is over (holds nothing; delete it or give it a new period)',
      render: r => badge(r.status) },
    { key: 'period', label: 'PERIOD', tip: 'Permanent, or From → To (both days included)', value: r => periodText(r.valid_from, r.valid_to) },
    { key: 'stores', label: 'STORES', align: 'right', tip: 'Stores with open pending this rule covers' },
    { key: 'lines', label: 'LINES', align: 'right', tip: 'Open pending lines (store × article) this rule covers, FRESH and GRT' },
    { key: 'units', label: 'UNITS', align: 'right', tip: 'Open pending units this rule covers (IS_CLOSED = 0)' },
    { key: 'held_units', label: K.separate ? 'SEPARATE NOW' : 'HELD NOW', align: 'right',
      tip: K.separate ? 'Units the next Generate BDC sends in the separate BDC (rule ACTIVE, not in an open BDC) — click for the lines'
        : 'Units this rule keeps out of the next BDC (rule ACTIVE, not in an open BDC) — click for the lines',
      // a separate rule has no held lines: its lines are the open pending it covers (the gap report's PENDING view)
      render: r => (r.held_units > 0 ? <button onClick={() => onGap({ kind, k1: r.k1, k2: r.k2, ...(K.separate ? { pending: true, status: 'PENDING' } : { status: 'HELD NOW' }) })}
        className={`${K.separate ? 'text-fuchsia-700' : 'text-amber-800'} hover:underline tabular-nums`}><Fig v={r.held_units} /></button> : <Fig v={0} />) },
    { key: 'in_bdc_units', label: 'IN OPEN BDC', align: 'right', tip: K.separate ? 'Units already in an open BDC (waiting for DO) — click for the lines' : 'Units already sent in an open BDC before the hold (waiting for DO) — click for the lines',
      render: r => (r.in_bdc_units > 0 ? <button onClick={() => onGap({ kind, k1: r.k1, k2: r.k2, status: 'IN OPEN BDC', ...(K.separate ? { pending: true } : {}) })} className="text-sky-700 hover:underline tabular-nums"><Fig v={r.in_bdc_units} /></button> : <Fig v={0} />) },
    { key: 'fresh_units', label: 'FRESH', align: 'right', tip: 'Of the units: FRESH pending' },
    { key: 'grt_units', label: 'GRT', align: 'right', tip: 'Of the units: GRT pending' },
    { key: 'added_by', label: 'ADDED BY', tip: 'Who added it (blank = added before BDC Hold)' },
    { key: 'added_at', label: 'ADDED (IST)', tip: 'When it was added', value: r => (r.added_at ? fmtDateTime(r.added_at, { seconds: false, label: false, fallback: '' }) : ''), sortValue: r => r.added_at || '' },
    { key: 'note', label: 'NOTE', wrap: true, tip: K.separate ? 'Why the MAJ_CAT has its own BDC' : 'Why the hold is there' },
  // rows / filters are deps so the TICK header box is drawn again when the shown rules change
  ], [kind, sel, byStatus, filters, search])   // eslint-disable-line react-hooks/exhaustive-deps

  const shown = useShown(byStatus, cols, filters, search)
  shownRef.current = shown
  const forChips = useShown(rows, cols, filters, search)
  const chip = (k, label) => {
    const n = k ? forChips.filter(r => r.status === k).length : forChips.length
    return (
      <button key={k || 'all'} onClick={() => setStatusF(k)} disabled={!n && statusF !== k}
        className={`px-2.5 py-1 rounded-full text-[10px] font-bold border disabled:opacity-40 ${statusF === k ? 'bg-indigo-600 text-white border-indigo-600' : 'bg-white text-gray-700 border-gray-200 hover:border-indigo-300'}`}>
        {label} · {n}
      </button>
    )
  }
  const ticked = (rows || []).filter(r => sel.has(r._key))

  const add = async () => {
    const body = { kind, note, ...periodBody(period) }
    if (storeKeyed) Object.assign(body, { stores: allStores ? 'ALL' : stores, values: addVals })
    else body.articles = values
    // values with no open pending today: the rule is kept and holds once pending comes
    const idle = storeKeyed && valueOpts ? addVals.filter(v => valueOpts.some(o => o.value.toUpperCase() === v && !o.lines)) : []
    setBusy(true); setLastAdd(null)
    try {
      const { data } = await pendAlcAPI.holdAdd(body)
      setLastAdd({ ...data, idle })
      toast.success(`${data.added} rule(s) added${data.already ? ` · ${data.already} already there (not changed)` : ''}`)
      if (data.added) { setStores(''); setValues(''); setPicked([]); setNote(''); setAllStores(!!K.separate) }
      load(); onChanged()
    } catch (e) {
      toast.error(e.response?.data?.detail || 'Add failed')
    } finally { setBusy(false) }
  }
  const keysBody = () => ticked.map(r => [r.k1, r.k2])
  const changePeriod = async () => {
    setBusy(true)
    try {
      const { data } = await pendAlcAPI.holdEdit({ kind, keys: keysBody(), note: editNote, ...periodBody(editPeriod) })
      toast.success(`Period changed for ${data.changed} rule(s)`)
      setEditOpen(false); setSel(new Set()); load(); onChanged()
    } catch (e) {
      toast.error(e.response?.data?.detail || 'Change failed')
    } finally { setBusy(false) }
  }
  const del = async () => {
    // in-page dialog — the browser's prompt box is not supported everywhere (the app's own browser refuses it)
    const held = ticked.reduce((s, r) => s + (r.held_units || 0), 0)
    const why = await promptDialog({
      tone: 'danger',
      title: `Delete ${ticked.length} ${K.label} rule${ticked.length === 1 ? '' : 's'}?`,
      subtitle: K.separate ? (held ? `${n0(held)} units go in the main BDC again` : 'No open pending goes in a separate BDC by them now')
        : held ? `${n0(held)} units held now go into the next BDC again` : 'They hold no open pending now',
      body: (
        <div className="max-h-[160px] overflow-auto border border-gray-200 rounded">
          <table className="text-[11px] w-full">
            <thead><tr className="bg-gray-50 text-gray-600">
              <th className="px-2 py-1 text-left">{K.k1}</th><th className="px-2 py-1 text-left">{K.k2}</th>
              <th className="px-2 py-1 text-left">PERIOD</th><th className="px-2 py-1 text-right">{K.separate ? 'SEPARATE NOW' : 'HELD NOW'}</th>
            </tr></thead>
            <tbody>
              {ticked.slice(0, 200).map(r => (
                <tr key={r._key} className="border-t border-gray-100">
                  <td className="px-2 py-0.5 font-mono font-bold">{r.k1 === 'ALL' ? 'ALL STORES' : r.k1}</td>
                  <td className="px-2 py-0.5 font-mono">{r.k2}</td>
                  <td className="px-2 py-0.5">{periodText(r.valid_from, r.valid_to)}</td>
                  <td className="px-2 py-0.5 text-right tabular-nums">{n0(r.held_units)}</td>
                </tr>
              ))}
            </tbody>
          </table>
          {ticked.length > 200 && <div className="px-2 py-1 text-[10px] text-gray-400">… and {ticked.length - 200} more</div>}
        </div>
      ),
      input: { label: 'Note — why', optional: true, multiline: true, placeholder: K.separate ? 'e.g. packed safely now' : 'e.g. festival over' },
      footnote: 'Kept in History with the period each rule had.',
      confirmLabel: `Delete ${ticked.length} rule${ticked.length === 1 ? '' : 's'}`,
    })
    if (why === null) return
    setBusy(true)
    try {
      const { data } = await pendAlcAPI.holdDelete({ kind, keys: keysBody(), note: why })
      toast.success(`${data.deleted} rule(s) deleted`)
      setSel(new Set()); load(); onChanged()
    } catch (e) {
      toast.error(e.response?.data?.detail || 'Delete failed')
    } finally { setBusy(false) }
  }

  return (
    <div className="space-y-2">
      <div className="text-[10px] text-gray-500">{K.what}. Table <span className="font-mono">{K.table}</span>.</div>

      {(acc.create || acc.upload) && (
        <div className="bg-white border border-gray-200 rounded-lg p-3 space-y-2">
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-[11px] font-extrabold flex items-center gap-1"><Plus size={12} /> {K.separate ? 'ADD SEPARATE BDC MAJ_CAT' : `ADD ${K.label.toUpperCase()} HOLD`}</span>
            <div className="flex-1" />
            {acc.upload && <>
              <button onClick={() => setUpOpen(true)} className={btn} title={`Add many ${ruleWord(K)}s from an Excel / CSV file — every row is checked before anything is saved`}>
                <Upload size={11} /> Upload file</button>
              <button onClick={() => downloadHoldTemplate(kind, { valueOpts })} className={btn} title="Blank Excel file with the columns and a How to fill sheet">
                <FileDown size={11} /> Template</button>
            </>}
          </div>
          {!acc.create && <div className="text-[10px] text-gray-500">Adding one by one needs the BDC Hold Add right — use Upload file.</div>}
          {acc.create && <div className="flex flex-wrap gap-3 items-start">
            {storeKeyed && (
              <div className="flex flex-col gap-1">
                <label className="text-[9px] font-bold text-gray-500 tracking-wide" htmlFor={`h-st-${kind}`}>STORES</label>
                <label className="inline-flex items-center gap-1 text-[11px]">
                  <input type="checkbox" checked={allStores} onChange={e => setAllStores(e.target.checked)} disabled={busy} className="accent-indigo-600" />
                  <b>All stores</b> <span className="text-gray-400">(one rule, new stores too)</span>
                </label>
                {!allStores && (
                  <textarea id={`h-st-${kind}`} value={stores} onChange={e => setStores(e.target.value)} disabled={busy} rows={3}
                    placeholder="HB06, HB08 or one per line" className="w-56 text-[11px] px-2 py-1 border border-gray-200 rounded font-mono" />
                )}
              </div>
            )}
            {storeKeyed ? (
              <div className="flex flex-col gap-1">
                <span className="text-[9px] font-bold text-gray-500 tracking-wide">{K.k2}(S)</span>
                <MultiPick id={`h-pick-${kind}`} value={picked} onChange={setPicked} disabled={busy}
                  options={valueOpts || []} loading={valueOpts == null} width="w-64" goneText="typed / not in ARS"
                  noneText={`Pick ${K.k2}(s)`} noneMeans="none"
                  tip={`Search and tick ${K.k2}(s). Each shows the open pending it has now (lines · units · stores); 'no open pending' = nothing to ${K.separate ? 'send' : 'hold'} today.`} />
                <textarea id={`h-v-${kind}`} value={values} onChange={e => setValues(e.target.value)} disabled={busy} rows={2}
                  aria-label={`Or type ${K.k2}(s)`}
                  placeholder={`or type / paste: ${kind === 'STORE_MAJCAT' ? 'L_DUFFLE, L_UPRIGHT' : K.separate ? 'HAND WASH, CLN_DISH_WASH' : 'KIDS'}`}
                  className="w-64 text-[11px] px-2 py-1 border border-gray-200 rounded font-mono" />
                {addVals.length > 0 && <span className="text-[10px] text-indigo-700 font-bold">{addVals.length} {K.k2}(s): {addVals.slice(0, 4).join(', ')}{addVals.length > 4 ? ' …' : ''}</span>}
              </div>
            ) : (
              <div className="flex flex-col gap-1">
                <label className="text-[9px] font-bold text-gray-500 tracking-wide" htmlFor={`h-v-${kind}`}>GEN_ART  CLR (one per line)</label>
                <textarea id={`h-v-${kind}`} value={values} onChange={e => setValues(e.target.value)} disabled={busy} rows={4}
                  placeholder={'1130141797 RED\n1130141797 BLU'}
                  className="w-64 text-[11px] px-2 py-1 border border-gray-200 rounded font-mono" />
              </div>
            )}
            <div className="flex flex-col gap-2">
              <span className="text-[9px] font-bold text-gray-500 tracking-wide">PERIOD</span>
              <PeriodInput value={period} onChange={setPeriod} disabled={busy} />
              <input value={note} onChange={e => setNote(e.target.value)} disabled={busy} placeholder="Note — why (optional)"
                aria-label="Note" className="w-72 text-[11px] px-2 py-1 border border-gray-200 rounded" />
              <button onClick={add} disabled={busy || (storeKeyed ? !addVals.length : !values.trim()) || (storeKeyed && !allStores && !stores.trim()) || (period.mode === 'PERIOD' && !period.from)}
                className="self-start inline-flex items-center gap-1 px-3 py-1 rounded bg-indigo-600 text-white font-bold text-[10px] disabled:opacity-50">
                <Plus size={11} /> {K.separate ? 'Add' : 'Add hold'}
              </button>
            </div>
          </div>}
          {lastAdd?.unknown_values?.length > 0 && (
            <div className="flex items-start gap-1.5 text-[10px] text-amber-800"><AlertTriangle size={12} className="shrink-0" />
              Added, but ARS has no stock or pending for: <span className="font-mono">{lastAdd.unknown_values.join(', ')}</span> — check the spelling.</div>
          )}
          {lastAdd?.idle?.length > 0 && (
            <div className="flex items-start gap-1.5 text-[10px] text-sky-800"><AlertTriangle size={12} className="shrink-0" />
              No open pending today for <span className="font-mono">{lastAdd.idle.join(', ')}</span> — the rule is kept and {K.separate ? 'applies' : 'holds'} as soon as pending comes.</div>
          )}
          {lastAdd?.already > 0 && (
            <div className="text-[10px] text-gray-500">{lastAdd.already} rule(s) were already there and were not changed — tick them below and use Change period.</div>
          )}
        </div>
      )}

      <div className="flex flex-wrap items-center gap-1.5">
        {chip('', 'ALL')}{chip('ACTIVE', 'ACTIVE')}{chip('UPCOMING', 'UPCOMING')}{chip('EXPIRED', 'EXPIRED')}
        <div className="flex-1" />
        {ticked.length > 0 && <span className="text-[10px] font-bold text-indigo-700">{ticked.length} ticked</span>}
        {acc.edit && <button onClick={() => { setEditOpen(o => !o); setEditPeriod({ mode: 'PERM', from: '', to: '' }); setEditNote('') }} disabled={!ticked.length || busy} className={btn}>
          <CalendarClock size={11} /> Change period</button>}
        {acc.del && <button onClick={del} disabled={!ticked.length || busy} className={`${btn} hover:border-red-300 hover:text-red-700`}>
          <Trash2 size={11} /> Delete</button>}
        <button onClick={load} disabled={loading} className={btn}><RefreshCw size={11} className={loading ? 'animate-spin' : ''} /> Refresh</button>
      </div>
      {editOpen && ticked.length > 0 && (
        <div className="bg-indigo-50/60 border border-indigo-200 rounded-lg p-2 flex flex-wrap items-center gap-3">
          <span className="text-[11px] font-bold">New period for {ticked.length} rule(s):</span>
          <PeriodInput value={editPeriod} onChange={setEditPeriod} disabled={busy} />
          <input value={editNote} onChange={e => setEditNote(e.target.value)} placeholder="Note (optional)" aria-label="Note for the change"
            className="w-56 text-[11px] px-2 py-1 border border-gray-200 rounded" />
          <button onClick={changePeriod} disabled={busy || (editPeriod.mode === 'PERIOD' && !editPeriod.from)}
            className="inline-flex items-center gap-1 px-3 py-1 rounded bg-indigo-600 text-white font-bold text-[10px] disabled:opacity-50">Save period</button>
          <button onClick={() => setEditOpen(false)} className={btn}>Cancel</button>
        </div>
      )}

      {rows == null ? <div className="bg-white border border-gray-200 rounded-lg p-8 text-center text-gray-400">Loading the rules…</div> : (
        <GhTable id={`rules_${kind}`} prefsPrefix={PREFS} exportPage={PAGE} csvName={`BDC_Hold_${kind}`}
          rows={byStatus} columns={cols} rowKey={keyOf} stickyFirst wrapHeader maxHeight="56vh"
          filters={filters} onFilters={setFilters} search={search} onSearch={setSearch}
          defaultHidden={K.separate ? ['added_at'] : ['added_at', 'fresh_units', 'grt_units']}
          rowClass={r => (sel.has(r._key) ? 'bg-indigo-50/60' : r.status === 'EXPIRED' ? 'text-gray-400' : r.k1 === 'ALL' ? 'bg-indigo-50/30' : '')}
          totals={sh => ({ _sel: '', k1: `TOTAL · ${sh.length}`, lines: sh.reduce((s, r) => s + r.lines, 0), units: sh.reduce((s, r) => s + r.units, 0),
            held_units: sh.reduce((s, r) => s + r.held_units, 0), in_bdc_units: sh.reduce((s, r) => s + r.in_bdc_units, 0),
            fresh_units: sh.reduce((s, r) => s + r.fresh_units, 0), grt_units: sh.reduce((s, r) => s + r.grt_units, 0) })}
          emptyText={rows.length ? 'No rules match these filters' : K.separate ? 'No Separate BDC MAJ_CATs yet' : `No ${K.label} holds yet`} />
      )}
      {upOpen && <UploadWindow kind={kind} acc={acc} rules={rows} valueOpts={valueOpts} onClose={() => setUpOpen(false)} onSaved={() => { load(); onChanged() }} />}
      {!acc.create && !acc.edit && !acc.del && !acc.upload && (
        <div className="text-[10px] text-gray-500">You can see the holds; adding, changing or deleting them needs the BDC Hold rights (Settings › Roles).</div>
      )}
      {!acc.exp && <div className="text-[10px] text-gray-400">CSV download needs the BDC Hold Export right.</div>}
      <div className="text-[10px] text-gray-400">A unit can be covered by two rules (e.g. a store rule and an ALL rule), so rule totals can count it twice; the Gap report counts each pending row once.</div>
    </div>
  )
}

function TickHead({ rowsRef, sel, setSel, keyOf, what = 'rule' }) {
  const shown = rowsRef.current || []
  const n = shown.filter(r => sel.has(keyOf(r))).length
  const all = shown.length > 0 && n === shown.length
  return (
    <input type="checkbox" checked={all} disabled={!shown.length} ref={el => { if (el) el.indeterminate = n > 0 && !all }}
      aria-label={`Tick or untick every shown ${what}`} title={all ? `Untick the shown ${what}s` : `Tick the ${shown.length} shown ${what}(s)`}
      onChange={() => setSel(p => { const s = new Set(p); shown.forEach(r => (all ? s.delete(keyOf(r)) : s.add(keyOf(r)))); return s })}
      onClick={e => e.stopPropagation()} className="accent-indigo-600" />
  )
}

// ── gap report ────────────────────────────────────────────────────────────
// a pending line as Adhoc Close knows it: SRC RDC + store + article + session
const gapKeyOf = (r) => [r.src_rdc, r.st_cd, r.article_number, r.session_id]
const gapKey = (r) => gapKeyOf(r).join('|')
const isHeld = (r) => r.status === 'HELD NOW'
// a failed file download carries its message as a Blob
const failText = async (e, fallback) => {
  let d = e?.response?.data
  if (d instanceof Blob) { try { d = JSON.parse(await d.text()) } catch { d = null } }
  return typeof d?.detail === 'string' ? d.detail : e?.message || fallback
}

// What the close takes, per hold (the confirmation window's body)
function HeldTable({ held }) {
  const th = 'px-2 py-1 font-bold'
  const td = 'px-2 py-0.5'
  return (
    <div className="max-h-[180px] overflow-auto border border-gray-200 rounded">
      <table className="text-[11px] w-full">
        <thead><tr className="bg-gray-50 text-gray-600">
          <th className={`${th} text-left`}>HELD ON</th><th className={`${th} text-left`}>HELD BY</th>
          <th className={`${th} text-right`}>STORES</th><th className={`${th} text-right`}>ROWS</th><th className={`${th} text-right`}>PCS</th>
        </tr></thead>
        <tbody>
          {held.by_hold.map(h => (
            <tr key={`${h.held_key}|${h.rule}`} className="border-t border-gray-100">
              <td className={`${td} font-mono font-bold`}>{h.held_key}</td><td className={td}>{h.rule}</td>
              <td className={`${td} text-right tabular-nums`}>{n0(h.stores)}</td>
              <td className={`${td} text-right tabular-nums`}>{n0(h.rows)}</td>
              <td className={`${td} text-right tabular-nums`}>{n0(h.units)}</td>
            </tr>
          ))}
          <tr className="border-t border-gray-200 bg-indigo-50/60 font-bold">
            <td className={td} colSpan={2}>TOTAL</td>
            <td className={`${td} text-right tabular-nums`}>{n0(held.stores)}</td>
            <td className={`${td} text-right tabular-nums`}>{n0(held.rows)}</td>
            <td className={`${td} text-right tabular-nums`}>{n0(held.units)}</td>
          </tr>
        </tbody>
      </table>
    </div>
  )
}

function GapTab({ focus, setFocus, onChanged }) {
  const preview = !!focus?.pending           // upload check: the open pending a rule WOULD cover (rule or not)
  const sepRule = !!KINDS[focus?.kind]?.separate   // a Separate BDC rule's lines (they are sent, not held)
  const HELD = preview ? 'PENDING' : 'HELD NOW'
  const [rows, setRows] = useState(null)
  const [err, setErr] = useState('')
  const [status, setStatus] = useState(focus?.status || '')
  const [filters, setFilters] = useState({})
  const [search, setSearch] = useState('')
  // → Adhoc Close: only held lines (a Separate BDC line is sent, an upload check's rule is not saved yet)
  const can = useAuthStore(s => s.can)
  const canFile = can(PAGE, 'EXPORT')
  const canClose = can(ADHOC_PAGE, 'DELETE')
  const acts = !preview && !sepRule && (canFile || canClose)
  const [sel, setSel] = useState(() => new Set())
  const [busy, setBusy] = useState('')           // '' | file | check | close
  const [rev, setRev] = useState(0)              // +1 = read the report again
  const tickRef = useRef([])                     // the held rows the table shows — the TICK header works on these
  useEffect(() => { setStatus(focus?.status || '') }, [focus])
  useEffect(() => {
    let live = true
    setRows(null); setErr(''); setSel(new Set())
    const params = focus?.kind ? { kind: focus.kind, ...(focus.k1 != null ? { k1: focus.k1, k2: focus.k2 } : {}), ...(preview ? { pending: true } : {}) } : {}
    pendAlcAPI.holdGap(params).then(({ data }) => { if (live) setRows(data?.data || []) })
      .catch(e => { if (live) setErr(e.response?.data?.detail || 'Could not read the gap report') })
    return () => { live = false }
  }, [focus?.kind, focus?.k1, focus?.k2, preview, rev])   // eslint-disable-line react-hooks/exhaustive-deps

  const cols = useMemo(() => [
    ...(acts ? [{ key: '_sel', label: 'TICK', nofilter: true, noexport: true,
      tip: 'Tick held rows to send them to Adhoc Close. Nothing ticked = every held row shown. Rows in an open BDC cannot be ticked.',
      head: <TickHead rowsRef={tickRef} sel={sel} setSel={setSel} keyOf={gapKey} what="held row" />,
      render: r => <input type="checkbox" checked={isHeld(r) && sel.has(gapKey(r))} disabled={!isHeld(r) || !!busy}
        onChange={() => setSel(p => { const s = new Set(p); const k = gapKey(r); s.has(k) ? s.delete(k) : s.add(k); return s })}
        aria-label={`Tick ${r.st_cd} ${r.material_no}`} title={isHeld(r) ? undefined : 'Already in an open BDC — left out of Adhoc Close here'}
        className="accent-indigo-600 disabled:opacity-30" /> }] : []),
    { key: 'status', label: 'STATUS', render: r => badge(r.status),
      tip: preview ? 'PENDING = not in a BDC yet (the rule would hold it) · IN OPEN BDC = already sent, waiting for DO'
        : 'HELD NOW = Generate BDC leaves it out · IN OPEN BDC = already sent before the hold, waiting for DO' },
    { key: 'rule', label: 'HELD BY', tip: preview ? 'A rule already in the tables that holds the line (blank = none yet)' : 'The first rule that holds the line' },
    { key: 'held_key', label: 'HELD ON', tip: 'What the rule matched: MAJ_CAT, division, GEN_ART / CLR' },
    { key: 'rules', label: 'ALL RULES', tip: 'Every active rule that matches the line' },
    { key: 'st_cd', label: 'ST_CD', tip: 'Receiving store', render: r => <span className="font-mono font-bold">{r.st_cd}</span> },
    { key: 'src_rdc', label: 'SRC RDC', tip: 'Dispatch warehouse' },
    { key: 'material_no', label: 'MATERIAL NO', tip: 'Article (no leading zeros)', render: r => <span className="font-mono">{r.material_no}</span> },
    { key: 'maj_cat', label: 'MAJ_CAT', tip: 'Category' },
    { key: 'gen_art_number', label: 'GEN_ART', tip: 'Generic article' },
    { key: 'clr', label: 'CLR', tip: 'Colour' },
    { key: 'alloc_type', label: 'TYPE', tip: 'FRESH / GRT' },
    { key: 'pend_qty', label: 'PEND', align: 'right', tip: 'Open pending = ALLOC − DO' },
    { key: 'alloc_qty', label: 'ALLOC', align: 'right', tip: 'Allocated' },
    { key: 'do_qty', label: 'DO', align: 'right', tip: 'DO received' },
    { key: 'approved_at', label: 'APPROVED (IST)', tip: 'When the allocation was approved', value: r => dshow(r.approved_at), sortValue: r => r.approved_at || '' },
    { key: 'age_days', label: 'AGE (DAYS)', align: 'right', tip: 'Days since approval — how long it has been pending' },
    { key: 'open_bdc_no', label: 'OPEN BDC NO', tip: 'The open BDC the line is in', render: r => <span className="font-mono">{r.open_bdc_no}</span> },
    { key: 'session_id', label: 'SESSION', tip: 'Allocation session' },
    { key: 'mode', label: 'MODE', tip: 'TBL / RL / TBC / MANUAL / 1SZ / BIN2BIN …' },
  // rows / status / filters / search are deps so the TICK header box is drawn again when the shown rows change
  ], [preview, acts, sel, busy, rows, status, filters, search])   // eslint-disable-line react-hooks/exhaustive-deps
  const pass = useShown(rows, cols, filters, search)
  const chip = (k, label) => {
    const set = k ? pass.filter(r => r.status === k) : pass
    return (
      <button key={k || 'all'} onClick={() => setStatus(k)} disabled={!set.length && status !== k}
        className={`px-2.5 py-1 rounded-full text-[10px] font-bold border disabled:opacity-40 ${status === k ? 'bg-indigo-600 text-white border-indigo-600' : 'bg-white text-gray-700 border-gray-200 hover:border-indigo-300'}`}>
        {label} · {set.length} rows · {n0(set.reduce((s, r) => s + r.pend_qty, 0))} u
      </button>
    )
  }
  const shown = (rows || []).filter(r => !status || r.status === status)
  const heldShown = pass.filter(r => isHeld(r) && (!status || r.status === status))
  tickRef.current = heldShown
  // what Adhoc Close takes: the ticked rows (also those a filter hides now), else every held row shown
  const ticked = sel.size ? (rows || []).filter(r => isHeld(r) && sel.has(gapKey(r))) : []
  const picked = ticked.length ? ticked : heldShown
  const shownKeys = ticked.length ? new Set(heldShown.map(gapKey)) : null
  const tickedHidden = shownKeys ? ticked.filter(r => !shownKeys.has(gapKey(r))).length : 0
  const keysOf = (list) => [...new Map(list.map(r => [gapKey(r), gapKeyOf(r)])).values()]

  const adhocFile = async () => {
    setBusy('file')
    try {
      saveBlob(await pendAlcAPI.holdGapAdhocFile(keysOf(picked)), `BDC_HOLD_ADHOC_CLOSE_${todayIst().replace(/-/g, '')}.xlsx`)
      toast.success('Adhoc Close file downloaded — upload it on Adhoc Close › Bulk upload')
    } catch (e) {
      toast.error(await failText(e, 'Adhoc Close file failed'))
    } finally { setBusy('') }
  }
  const adhocClose = async () => {
    const keys = keysOf(picked)
    setBusy('check')
    let chk
    try {
      chk = (await pendAlcAPI.holdGapAdhocClose({ keys, dry_run: true })).data
    } catch (e) {
      toast.error(await failText(e, 'Check failed')); setBusy(''); return
    }
    setBusy('')
    const held = chk.held
    const left = [held.left_in_bdc && `${n0(held.left_in_bdc)} already in an open BDC`,
      held.left_gone && `${n0(held.left_gone)} not held any more`,
      held.left_no_store && `${n0(held.left_no_store)} without store or session`].filter(Boolean).join(', ')
    if (!chk.lines_total) { toast(`Nothing to close: ${left || 'no held rows'}`); setRev(v => v + 1); return }
    const n = chk.pend_rows_closed
    const remarks = await promptDialog({
      tone: 'danger',
      title: 'Adhoc close this held pending?',
      subtitle: ticked.length ? `${n0(ticked.length)} ticked rows${tickedHidden ? ` (${n0(tickedHidden)} hidden by the filters)` : ''}` : 'Nothing ticked: every held row shown',
      body: <HeldTable held={held} />,
      bullets: [
        'All pending of these rows closes. For a part only, use the Adhoc Close file and type the QTY.',
        'The hold stops the BDC, not the allocation: the next allocation can give the same store × MAJ_CAT again.',
        ...(left ? [`Left out: ${left}.`] : []),
      ],
      input: { label: 'Remarks', multiline: true, rows: 2, placeholder: 'Why these are closed — e.g. L_UPRIGHT not to be sent this season',
               hint: 'Saved on every closed row (REMARKS) and in the Operations Log' },
      confirmLabel: `Adhoc close ${n0(n)} row${n === 1 ? '' : 's'}`,
      footnote: 'Can be reverted from Pending Allocation › Operations Log',
    })
    if (remarks === null) return
    setBusy('close')
    try {
      const { data } = await pendAlcAPI.holdGapAdhocClose({ keys, reason: remarks, dry_run: false })
      toast.success(`${n0(data.pend_rows_closed)} rows closed · ${n0(data.qty_cancelled)} pcs cancelled`)
    } catch (e) {
      toast.error(await failText(e, 'Adhoc close failed'))
    } finally { setBusy(''); setRev(v => v + 1); onChanged?.() }
  }
  return (
    <div className="space-y-2">
      <div className="text-[10px] text-gray-500">{sepRule
        ? 'Open pending (ARS_PEND_ALC, IS_CLOSED = 0, PEND > 0) this Separate BDC rule covers. PENDING = not in a BDC yet — the next Generate BDC sends it in the separate BDC while the rule is active (unless a hold keeps it back: HELD BY); IN OPEN BDC = already sent, waiting for DO.'
        : preview
        ? 'Open pending (ARS_PEND_ALC, IS_CLOSED = 0, PEND > 0) this rule covers now — before it is saved. PENDING = not in a BDC yet (the rule would hold it while active); IN OPEN BDC = already sent, waiting for DO.'
        : <>Open pending (ARS_PEND_ALC, IS_CLOSED = 0, PEND &gt; 0) that the ACTIVE hold rules match. HELD NOW = planned to be held and still pending; IN OPEN BDC = it was sent in a BDC before the hold.</>}</div>
      <div className="flex flex-wrap items-center gap-1.5">
        {chip('', 'ALL')}{chip(HELD, HELD)}{chip('IN OPEN BDC', 'IN OPEN BDC')}
        {focus?.kind && (
          <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full bg-indigo-50 text-indigo-700 text-[10px] font-bold">
            Rule: {KINDS[focus.kind].short}{focus.k1 != null ? ` · ${focus.k1} · ${focus.k2}` : ''}
            {setFocus && <X size={10} className="cursor-pointer" onClick={() => setFocus(null)} aria-label="Show every rule's lines" />}
          </span>
        )}
        {acts && rows != null && !err && <>
          <div className="flex-1" />
          <span className="text-[10px] text-gray-500">
            {ticked.length ? <><b className="text-indigo-700">{n0(ticked.length)} ticked</b>{tickedHidden ? ` (${n0(tickedHidden)} hidden by the filters)` : ''} · {n0(picked.reduce((s, r) => s + r.pend_qty, 0))} pcs
              <button onClick={() => setSel(new Set())} disabled={!!busy} className="ml-1 text-indigo-700 hover:underline">Clear</button></>
              : <>Nothing ticked = all {n0(heldShown.length)} held rows shown</>}
          </span>
          {canFile && (
            <button onClick={adhocFile} disabled={!picked.length || !!busy} className={btn}
              title="These rows as a ready-filled Excel for Adhoc Close › Bulk upload: delete rows you want to keep, type a QTY to close only a part">
              {busy === 'file' ? <Loader2 size={11} className="animate-spin" /> : <FileSpreadsheet size={11} />} Adhoc Close file</button>
          )}
          <button onClick={adhocClose} disabled={!canClose || !picked.length || !!busy} className={`${btn} hover:border-red-300 hover:text-red-700`}
            title={canClose ? 'Close all pending of these rows now — checked first, then you confirm with remarks' : "Needs the Adhoc Close right 'Close rows' (Settings › Roles)"}>
            {busy === 'check' || busy === 'close' ? <Loader2 size={11} className="animate-spin" /> : <XCircle size={11} />}
            {busy === 'check' ? ' Checking…' : busy === 'close' ? ' Closing…' : ' Adhoc close…'}</button>
        </>}
      </div>
      {err ? <div className="p-6 text-center text-red-700">{err}</div>
        : rows == null ? <div className="bg-white border border-gray-200 rounded-lg p-8 text-center text-gray-400">Reading the open pending…</div>
          : (
            <GhTable id="gap" displayFrom={`rules_STORE_MAJCAT`} prefsPrefix={PREFS} exportPage={PAGE} csvName="BDC_Hold_gap_report"
              rows={shown} columns={cols} rowKey={(r, i) => `${r.session_id}|${r.src_rdc}|${r.st_cd}|${r.article_number}|${i}`} stickyFirst wrapHeader maxHeight="60vh"
              filters={filters} onFilters={setFilters} search={search} onSearch={setSearch}
              defaultHidden={['gen_art_number', 'clr', 'alloc_qty', 'do_qty', 'session_id', 'mode']}
              rowClass={r => (acts && sel.has(gapKey(r)) && isHeld(r) ? 'bg-indigo-50/60' : r.status === 'IN OPEN BDC' ? 'bg-sky-50/50' : '')}
              totals={sh => ({ ...(acts ? { _sel: '', status: `TOTAL · ${sh.length.toLocaleString('en-IN')}` } : {}), pend_qty: sh.reduce((s, r) => s + r.pend_qty, 0),
                alloc_qty: sh.reduce((s, r) => s + r.alloc_qty, 0), do_qty: sh.reduce((s, r) => s + r.do_qty, 0) })}
              emptyText={rows.length ? 'No rows match these filters' : preview ? 'No open pending for this rule now' : 'No open pending is held — nothing planned to be held is pending'} />
          )}
    </div>
  )
}

// ── history ───────────────────────────────────────────────────────────────
function HistoryTab() {
  const [rows, setRows] = useState(null)
  const [filters, setFilters] = useState({})
  const [search, setSearch] = useState('')
  useEffect(() => {
    pendAlcAPI.holdHistory().then(({ data }) => setRows(data?.data || [])).catch(() => setRows([]))
  }, [])
  const cols = useMemo(() => [
    { key: 'changed_at', label: 'WHEN (IST)', value: r => (r.changed_at ? fmtDateTime(r.changed_at, { seconds: false, label: false, fallback: '' }) : ''), sortValue: r => r.changed_at || '' },
    { key: 'changed_by', label: 'WHO' },
    { key: 'action', label: 'ACTION', tip: 'ADD / EDIT (period changed) / DELETE',
      render: r => <span className={`px-1.5 py-0.5 rounded text-[9px] font-bold ${r.action === 'DELETE' ? 'bg-red-50 text-red-700' : r.action === 'ADD' ? 'bg-green-50 text-green-700' : 'bg-indigo-50 text-indigo-700'}`}>{r.action}</span> },
    { key: 'label', label: 'TABLE', tip: 'Which hold (or the Separate BDC list)' },
    { key: 'k1', label: 'STORE / GEN_ART', render: r => <span className="font-mono">{r.k1}</span> },
    { key: 'k2', label: 'MAJ_CAT / DIV / CLR', render: r => <span className="font-mono">{r.k2}</span> },
    { key: 'period', label: 'PERIOD', tip: 'The period set by the change (ADD / EDIT)', value: r => (r.action === 'DELETE' ? '' : periodText(r.valid_from, r.valid_to)) },
    { key: 'old_period', label: 'WAS', tip: 'The period before (EDIT / DELETE)', value: r => (r.action === 'ADD' ? '' : periodText(r.old_from, r.old_to)) },
    { key: 'note', label: 'NOTE', wrap: true },
    { key: 'source', label: 'SOURCE', tip: 'PAGE = made on this page · UPLOAD · <file> = from an uploaded file' },
  ], [])
  return rows == null ? <div className="bg-white border border-gray-200 rounded-lg p-8 text-center text-gray-400">Loading the history…</div> : (
    <GhTable id="history" displayFrom="rules_STORE_MAJCAT" prefsPrefix={PREFS} exportPage={PAGE} csvName="BDC_Hold_history"
      rows={rows} columns={cols} rowKey={r => r.id} wrapHeader maxHeight="62vh"
      filters={filters} onFilters={setFilters} search={search} onSearch={setSearch}
      emptyText="No changes yet — every add, period change and delete made here is listed" />
  )
}

// ── page ──────────────────────────────────────────────────────────────────
export default function PendAlcBdcHoldPage() {
  const [sp] = useSearchParams()
  const [tab, setTab] = useState(() => (KINDS[sp.get('tab')] ? sp.get('tab') : 'STORE_MAJCAT'))
  const [sum, setSum] = useState(null)
  const [focus, setFocus] = useState(null)      // gap report focus { kind, k1, k2, status }
  const loadSum = useCallback(() => {
    pendAlcAPI.holdSummary().then(({ data }) => setSum(data?.data || null)).catch(() => setSum(null))
  }, [])
  useEffect(() => { loadSum() }, [loadSum])
  const openGap = (f) => { setFocus(f); setTab('GAP') }
  const t = sum?.tables || {}
  const tabBtn = (k, label, sub) => (
    <button key={k} onClick={() => { setTab(k); if (k === 'GAP') setFocus(null) }} aria-pressed={tab === k}
      className={`px-3 py-1.5 rounded-t border-b-2 text-[11px] font-bold ${tab === k ? 'border-indigo-600 text-indigo-700 bg-white' : 'border-transparent text-gray-500 hover:text-gray-800'}`}>
      {label}{sub ? <span className="ml-1 text-[10px] font-normal text-gray-400">{sub}</span> : null}
    </button>
  )
  const kpiRules = (k) => {
    const x = t[k] || {}
    return (
      <Kpi key={k} label={KINDS[k].label.toUpperCase()} value={sum ? (x.rules || 0).toLocaleString('en-IN') : '…'} active={tab === k} onClick={() => setTab(k)}
        sub={!sum ? 'loading…' : x.exists === false ? 'table missing' : `${x.active || 0} active · ${x.upcoming || 0} upcoming · ${x.expired || 0} expired${k !== 'ARTICLE_HOLD' ? ` · ${x.all_store_rules || 0} ALL-store` : ''}`}
        tip={`Rules in ${KINDS[k].table}`} />
    )
  }
  return (
    <div className="p-4 space-y-3 text-[11px] text-gray-800 bg-gray-50 min-h-screen">
      <div className="flex items-center gap-2.5 flex-wrap">
        <ShieldOff size={16} className="text-indigo-600" />
        <div>
          <div className="text-[13px] font-extrabold">BDC Hold</div>
          <div className="text-[10px] text-gray-400">What Generate BDC must not send — store × MAJ_CAT, store × division, article colour · and the MAJ_CATs it sends in a separate BDC · permanent or for a period · every change kept in history</div>
        </div>
        <div className="flex-1" />
        <Link to="/pend-alc/generate-bdc" className={btn}><FileDown size={11} /> Generate BDC</Link>
        <button onClick={loadSum} className={btn}><RefreshCw size={11} /> Refresh</button>
      </div>

      <div className="flex flex-wrap gap-2">
        {kpiRules('STORE_MAJCAT')}{kpiRules('DIV_DELETE')}{kpiRules('ARTICLE_HOLD')}
        <Kpi label="HELD NOW" value={sum ? <Fig v={sum.held_units || 0} /> : '…'} tone="text-amber-700"
          sub={sum ? `${n0(sum.held_rows)} pending rows · ${n0(sum.gap_stores)} stores` : 'reading the open pending…'} onClick={sum?.held_rows ? () => openGap({ status: 'HELD NOW' }) : undefined}
          tip="Open pending the active rules keep out of the next BDC — click for the gap report" />
        <Kpi label="IN OPEN BDC" value={sum ? <Fig v={sum.in_bdc_units || 0} /> : '…'} tone="text-sky-700"
          sub={sum ? `${n0(sum.in_bdc_rows)} rows sent before the hold` : 'reading the open pending…'} onClick={sum?.in_bdc_rows ? () => openGap({ status: 'IN OPEN BDC' }) : undefined}
          tip="Open pending the rules match that was already sent in an open BDC (waiting for DO)" />
        {kpiRules('SEPARATE_BDC')}
        <Kpi label="SEPARATE BDC NOW" value={sum ? <Fig v={sum.separate_units || 0} /> : '…'} tone="text-fuchsia-700"
          sub={sum ? `${n0(sum.separate_rows)} pending rows · ${n0(sum.separate_stores)} stores · GRT ${n0(sum.separate_grt_units)}` : 'reading the open pending…'}
          onClick={() => setTab('SEPARATE_BDC')}
          tip="Open pending of the Separate BDC MAJ_CATs (rules active) not yet in a BDC and not held — the next Generate BDC sends it in a separate BDC per SRC RDC" />
      </div>

      <div className="flex flex-wrap gap-1 border-b border-gray-200">
        {tabBtn('STORE_MAJCAT', 'Store × MAJ_CAT', t.STORE_MAJCAT ? `(${t.STORE_MAJCAT.rules})` : '')}
        {tabBtn('DIV_DELETE', 'Store × division', t.DIV_DELETE ? `(${t.DIV_DELETE.rules})` : '')}
        {tabBtn('ARTICLE_HOLD', 'Article hold', t.ARTICLE_HOLD ? `(${t.ARTICLE_HOLD.rules})` : '')}
        {tabBtn('SEPARATE_BDC', 'Separate BDC', t.SEPARATE_BDC ? `(${t.SEPARATE_BDC.rules})` : '')}
        {tabBtn('GAP', 'Gap report', sum ? `(${n0(sum.gap_rows)} rows)` : '')}
        {tabBtn('HISTORY', <span className="inline-flex items-center gap-1"><History size={11} /> History</span>)}
      </div>

      {KINDS[tab] && <RulesTab key={tab} kind={tab} onGap={openGap} onChanged={loadSum} />}
      {tab === 'GAP' && <GapTab focus={focus} setFocus={setFocus} onChanged={loadSum} />}
      {tab === 'HISTORY' && <HistoryTab />}
    </div>
  )
}
