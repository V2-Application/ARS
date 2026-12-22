/**
 * Reports › Grid Hierarchy — approvals (backend grid_hierarchy_approval.py) on the approval engine: who
 * approves comes from Settings › Approvals (the first Grid Hierarchy row whose column and condition fit
 * names an approval set and an engine — Any one above, Step by step, All approve or No approval); each
 * approver approves the MAJ_CATs of their data scope, a MAJ_CAT is written as soon as nothing more is needed
 * for it; an admin's or the set's top-level approver's own change is written at once.
 *
 *   RequestsTab    Approvals (waiting for you) / My requests / everyone's
 *   RequestWindow  one request (layout A): change / when / remarks boxes, one line on what waits and for whom,
 *                  the trail as a timeline of the last round (earlier rounds folded), cells / approvers / mails
 *                  on demand (slim shared table); Approve / Return / Reject (approver), Withdraw (maker); a
 *                  returned request: Resend as it is (reply), Take today's values, or Edit on the matrix
 *   WhoApprovesTab the Grid Hierarchy rows of Settings › Approvals, read-only (components/approvals/WhoApproves)
 *   RoutePreview   in the Save dialog: who would approve the changes, or no approval needed, or why not
 *
 * access: export-open — every table here is GhTable with exportPage = PAGE_GRID_HIERARCHY_REPORT, which
 * shows Export ▾ only with can(page, 'EXPORT') (GhTable.jsx canExport).
 */
import { useState, useEffect } from 'react'
import { Loader2, X, AlertTriangle, Clock, CheckCircle2, ChevronDown, ChevronRight, Mail, Users } from 'lucide-react'
import toast from 'react-hot-toast'
import { gridHierarchyReportAPI as api } from '../services/api'
import { GhTable, fmt, Fig } from '@/components/reports/GhTable'
import WhoApproves from '@/components/approvals/WhoApproves'

const PAGE = 'PAGE_GRID_HIERARCHY_REPORT'
const PREFS = 'gridHierApprovals.table.'
const STATUS_TONE = {
  PARKED: 'bg-amber-100 text-amber-800', APPLIED: 'bg-emerald-100 text-emerald-800', RETURNED: 'bg-orange-100 text-orange-800',
  REJECTED: 'bg-red-100 text-red-700', WITHDRAWN: 'bg-gray-100 text-gray-500',
}
const STATUS_TEXT = { PARKED: 'Waiting', APPLIED: 'Written', RETURNED: 'Returned — your action', REJECTED: 'Rejected', WITHDRAWN: 'Withdrawn' }
export const ReqChip = ({ s }) => <span className={`px-1.5 py-0.5 rounded text-[11px] font-semibold whitespace-nowrap ${STATUS_TONE[s] || 'bg-gray-100'}`}>{STATUS_TEXT[s] || s}</span>
const dmy = (s) => (s ? `${s.slice(8, 10)}-${s.slice(5, 7)}-${s.slice(0, 4)}` : '')
const whenOf = (r) => (r.VALID_FROM ? `${dmy(r.VALID_FROM)} → ${r.HAS_CONTINUE && !r.VALID_TO ? 'continue' : dmy(r.VALID_TO) || 'continue'}` : 'dates differ by cell')
const bell = () => window.dispatchEvent(new Event('ars:bell'))

// ── who would approve (Save dialog) ─────────────────────────────────────────
export function RoutePreview({ changes, onState }) {
  const [r, setR] = useState(null)
  const key = JSON.stringify(changes.map(c => [c.maj_cat, c.column, !!c.no_end]))
  useEffect(() => {
    let live = true
    setR(null)
    const t = setTimeout(() => {
      api.route({ changes, remarks: '' }).then(x => {
        if (!live) return
        const d = x.data?.data || {}
        setR(d)
        onState?.({ direct: !!d.DIRECT, error: d.ERROR || null })
      }).catch(e => live && setR({ ERROR: e?.response?.data?.detail || 'Could not work out the approvers' }))
    }, 250)
    return () => { live = false; clearTimeout(t) }
  }, [key])   // eslint-disable-line react-hooks/exhaustive-deps
  if (!r) return <div className="flex items-center gap-1 text-gray-500"><Loader2 size={12} className="animate-spin" /> Working out who approves…</div>
  if (r.ERROR) return <div className="p-2 rounded border border-red-200 bg-red-50 text-red-700"><b>Cannot be submitted:</b> {r.ERROR}</div>
  const via = [r.SET_TEXT && `set ${r.SET_TEXT}`, r.ENGINE_NAME, r.RULE].filter(Boolean).join(' · ')
  if (r.DIRECT) {
    return (
      <div className="p-2 rounded border border-emerald-200 bg-emerald-50 text-emerald-800"><b>No approval needed</b> — {r.NOTE
        ? r.NOTE.replace(/^no approval needed — /, '') : `made by ${r.DIRECT}`}: written when you save.</div>
    )
  }
  const steps = new Set((r.APPROVERS || []).map(a => a.ENTRY)).size > 1
  const how = r.ENGINE_NAME === 'Step by step' ? 'Each level approves in turn; the last one writes each MAJ_CAT of its part.'
    : r.ENGINE_NAME === 'All approve' ? 'Every level approves; a MAJ_CAT is written once every level has approved it.'
      : 'One approval is enough for each MAJ_CAT — the first eligible approver whose data scope holds it; their MAJ_CATs are written as soon as they approve.'
  return (
    <div className="p-2 rounded border border-indigo-200 bg-indigo-50/60 text-gray-700 space-y-1">
      <div><b>Goes for approval</b>{via ? <span className="text-gray-500"> ({via})</span> : null}. {how}
        {r.WHY?.length ? <span className="text-gray-500"> ({r.WHY.join('; ')})</span> : null}</div>
      <table className="w-full">
        <thead><tr className="text-left text-gray-500">{steps && <th className="pr-2 font-normal">STEP</th>}<th className="pr-2 font-normal">APPROVER</th><th className="pr-2 font-normal">LEVEL</th><th className="font-normal">APPROVES</th></tr></thead>
        <tbody>{(r.APPROVERS || []).map(a => (
          <tr key={`${a.ENTRY}-${a.MOBILE}`}>{steps && <td className="pr-2">{a.ENTRY + 1}</td>}<td className="pr-2 font-semibold">{a.LABEL}</td><td className="pr-2">L{a.LEVEL}</td><td>{a.WHOLE ? 'every MAJ_CAT' : a.PART_TEXT}</td></tr>
        ))}</tbody>
      </table>
    </div>
  )
}

export function RequestsTab({ box, openReq, reloadKey }) {
  const [rows, setRows] = useState(null)
  const [scope, setScope] = useState(box === 'all' ? 'all' : box)
  useEffect(() => { setScope(box) }, [box])
  useEffect(() => {
    setRows(null)
    api.requests({ box: scope }).then(r => setRows(r.data.data || [])).catch(e => {
      toast.error(e?.response?.data?.detail || 'Could not read the requests'); setRows([])
    })
  }, [scope, reloadKey])
  const link = (r) => <button onClick={() => openReq(r.REQ_ID)} className="font-semibold text-indigo-700 hover:underline">REQ-{r.REQ_ID}</button>
  const cols = [
    { key: 'REQ_ID', label: 'REQUEST', value: r => r.REQ_ID, render: link },
    { key: 'ROUND', label: 'ROUND', align: 'right', tip: 'Sent how many times — a returned request the maker resent is round 2, 3 …' },
    { key: 'STATUS', label: 'STATUS', value: r => STATUS_TEXT[r.STATUS] || r.STATUS, render: r => <ReqChip s={r.STATUS} /> },
    ...(scope === 'approve' ? [{ key: 'YOUR_PART', label: 'YOUR PART', w: 220 }] : []),
    { key: 'WAITING', label: scope === 'approve' ? 'APPROVED SO FAR' : 'APPROVAL', w: 280,
      value: r => (r.STATUS === 'PARKED' ? (r.APPROVED_BY || []).map(x => `${x.BY}: ${x.PART}`).join('; ') || 'nobody yet'
        : r.DIRECT ? `no approval needed (${r.DIRECT})` : r.DECIDED_BY ? `${STATUS_TEXT[r.STATUS]} by ${r.DECIDED_BY}` : ''),
      render: r => (r.STATUS === 'PARKED'
        ? <span>{(r.APPROVED_BY || []).length ? (r.APPROVED_BY || []).map(x => `${x.BY}: ${x.PART}`).join('; ') : <span className="text-gray-400">nobody yet</span>}
          {r.LEFT?.length ? <span className="text-amber-700"> · waiting: {r.LEFT.slice(0, 3).join(', ')}{r.LEFT.length > 3 ? ` (+${r.LEFT.length - 3})` : ''}</span> : null}</span>
        : <span className="text-gray-600">{r.DIRECT ? `no approval needed (${r.DIRECT})` : r.DECIDED_BY ? `${STATUS_TEXT[r.STATUS]} by ${r.DECIDED_BY}` : ''}</span>) },
    { key: 'CELLS', label: 'CELLS', align: 'right',
      render: r => (r.CELLS ? <button onClick={() => openReq(r.REQ_ID)} className="text-indigo-700 hover:underline"><Fig v={r.CELLS} /></button> : 0) },
    { key: 'MAJ_CATS', label: 'MAJ_CATS', align: 'right',
      render: r => (r.MAJ_CATS ? <button onClick={() => openReq(r.REQ_ID)} className="text-indigo-700 hover:underline"><Fig v={r.MAJ_CATS} /></button> : 0) },
    { key: 'COLUMNS', label: 'COLUMNS' },
    { key: 'WHEN', label: 'WHEN', value: whenOf },
    { key: 'SOURCE', label: 'FROM', value: r => (r.SOURCE === 'UPLOAD' ? `File ${r.FILE_NAME || ''}` : 'Screen') },
    { key: 'CREATED_NAME', label: 'MADE BY', value: r => r.CREATED_NAME || r.CREATED_BY },
    { key: 'SUBMITTED_AT', label: 'SUBMITTED (IST)' },
    { key: 'DECIDED_AT', label: 'CLOSED (IST)' },
    { key: 'REMARKS', label: 'REMARKS', wrap: true, w: 280 },
  ]
  const empty = { approve: 'Nothing waits for your approval.', mine: 'You have not submitted a change yet.', all: 'No request yet.' }
  return (
    <div className="space-y-2 text-xs">
      {box !== 'approve' && (
        <div className="flex items-center gap-1">
          {[['mine', 'Mine'], ['all', "Everyone's"]].map(([k, t]) => (
            <button key={k} onClick={() => setScope(k)}
              className={`px-2 py-0.5 rounded border ${scope === k ? 'bg-indigo-600 text-white border-indigo-600' : 'border-gray-300 text-gray-600 hover:bg-gray-50'}`}>{t}</button>
          ))}
        </div>
      )}
      {box === 'approve' && (
        <div className="text-gray-500">Requests you can approve now: Settings › Approvals names you at the level the request waits for, you have
          the Approve right, and your data scope holds MAJ_CATs of it your approval still counts for. A MAJ_CAT is written as soon as nothing
          more is needed for it.</div>
      )}
      {!rows ? <div className="flex items-center gap-2 text-gray-500"><Loader2 size={14} className="animate-spin" /> Reading…</div> : (
        <GhTable id={`requests-${scope}`} prefsPrefix={PREFS} exportPage={PAGE} rows={rows} columns={cols} rowKey={r => r.REQ_ID}
          maxHeight="60vh" csvName={`grid_hierarchy_requests_${scope}`} emptyText={empty[scope]}
          rowClass={r => (r.STATUS === 'PARKED' ? 'bg-amber-50/40' : '')} />
      )}
    </div>
  )
}

// ── one request (layout A, user's pick 2026-11-11): the change, the dates and the remarks in three boxes; one
// line saying what waits and for whom; the trail as a timeline of the last round (earlier rounds folded);
// cells / approvers / mails open on demand on the slim shared table; the decision at the bottom ──
const STEP = {
  SUBMIT: ['Submitted', 'bg-indigo-50 text-indigo-700'], RESUBMIT: ['Resent', 'bg-indigo-50 text-indigo-700'],
  APPROVE: ['Approved', 'bg-emerald-50 text-emerald-700'], APPLY: ['Written', 'bg-emerald-100 text-emerald-800'],
  NO_APPROVAL: ['No approval needed', 'bg-emerald-50 text-emerald-700'], RETURN: ['Returned', 'bg-orange-50 text-orange-700'],
  REJECT: ['Rejected', 'bg-red-50 text-red-700'], WITHDRAW: ['Withdrawn', 'bg-gray-100 text-gray-600'],
}
const stamp = (at) => (at ? `${dmy(at.slice(0, 10))} ${at.slice(11, 16)}` : '')
const byOf = (x) => `${x.BY_NAME || x.BY_USER}${x.LEVEL ? ` (L${x.LEVEL})` : ''}`
const nextDay = (s) => { const t = new Date(`${s}T00:00:00Z`); t.setUTCDate(t.getUTCDate() + 1); return t.toISOString().slice(0, 10) }
const quiet = (c) => String(c || '').replace(/^part: [^—]*(— )?/, '').trim()      // an approval's part is shown as its own chip

// the trail in rounds: a round starts at a submit or a resend
function roundsOf(log) {
  const out = []
  log.forEach(x => {
    if (x.ACTION === 'SUBMIT' || x.ACTION === 'RESUBMIT' || !out.length) out.push([])
    out[out.length - 1].push(x)
  })
  return out
}

function Timeline({ log }) {
  const [all, setAll] = useState(false)
  const rs = roundsOf(log)
  const last = rs[rs.length - 1] || []
  const answered = (rs.length > 1 ? rs[rs.length - 2] : []).filter(x => x.ACTION === 'RETURN').slice(-1)
  const returns = rs.slice(0, -1).flat().filter(x => x.ACTION === 'RETURN')
  const count = returns.reduce((m, x) => ({ ...m, [x.BY_NAME || x.BY_USER]: (m[x.BY_NAME || x.BY_USER] || 0) + 1 }), {})
  const names = Object.entries(count).map(([n, c]) => (c > 1 ? `${n} ×${c}` : n)).join(', ')
  const shown = all ? log : [...answered, ...last]
  const roundOf = (x) => rs.findIndex(g => g.includes(x)) + 1
  return (
    <div>
      {rs.length > 1 && (
        <button onClick={() => setAll(a => !a)} className="flex items-center gap-1 mb-1.5 text-gray-500 hover:text-gray-800">
          {all ? <ChevronDown size={12} /> : <ChevronRight size={12} />}
          {all ? 'Hide earlier rounds'
            : `Rounds 1–${rs.length - 1}${returns.length ? ` · returned ${returns.length} time${returns.length > 1 ? 's' : ''} (${names})` : ''} — show`}
        </button>
      )}
      <ol className="border-l-2 border-gray-200 pl-3 space-y-2">
        {shown.map(x => {
          const [text, tone] = STEP[x.ACTION] || [x.ACTION, 'bg-gray-100 text-gray-600']
          const note = x.ACTION === 'APPROVE' ? quiet(x.COMMENT) : x.ACTION === 'APPLY' || x.ACTION === 'NO_APPROVAL' ? '' : x.COMMENT
          return (
            <li key={x.ID}>
              <span className={`px-1.5 py-0.5 rounded text-[11px] font-semibold ${tone}`}>
                {text}{x.ACTION === 'RESUBMIT' ? ` · round ${roundOf(x)}` : ''}{x.ACTION === 'APPROVE' && x.PART ? ` · ${x.PART.join(', ')}` : ''}
              </span>
              <b className="ml-1.5 text-gray-800">{byOf(x)}</b>
              <span className="ml-1.5 text-gray-400" title={x.AT}>{stamp(x.AT)}</span>
              {x.ACTION === 'APPLY' && x.COMMENT && <span className="ml-1.5 text-gray-500">{x.COMMENT}</span>}
              {note && <div className="text-gray-600">“{note}”</div>}
            </li>
          )
        })}
      </ol>
    </div>
  )
}

function Box({ label, children, sub }) {
  return (
    <div className="min-w-0 rounded border border-gray-200 bg-slate-50/60 px-3 py-2">
      <div className="text-[11px] text-gray-500">{label}</div>
      <div className="text-gray-800 truncate">{children}</div>
      {sub && <div className="text-gray-500 truncate">{sub}</div>}
    </div>
  )
}

export function RequestWindow({ id, canApprove, onClose, onChanged, onEditOnMatrix }) {
  const [d, setD] = useState(null)
  const [comment, setComment] = useState('')
  const [reply, setReply] = useState('')
  const [stale, setStale] = useState(null)           // resend refused: cells changed in the table since
  const [busy, setBusy] = useState(false)
  const [open, setOpen] = useState({})               // the parts opened below: cells, approvers, mails
  const [sure, setSure] = useState(false)            // Withdraw asks here, in the window (no browser pop-up)
  const load = () => api.request(id).then(r => {
    const x = r.data.data
    setD(x)
    setOpen(o => (o.id === id ? o : { id, cells: (x.cells || []).length > 1 }))
  }).catch(e => {
    toast.error(e?.response?.data?.detail || 'Could not read the request'); onClose()
  })
  useEffect(() => { setD(null); load() }, [id])   // eslint-disable-line react-hooks/exhaustive-deps
  const act = async (fn, okText) => {
    setBusy(true)
    try {
      const r = await fn()
      toast.success(r.data?.message || okText, { duration: 7000 })
      setComment(''); await load(); onChanged?.(); bell()
    } catch (e) {
      toast.error(e?.response?.data?.detail || 'Not done', { duration: 9000 }); load()
    } finally {
      setBusy(false)
    }
  }
  const decide = (action) => act(() => api.decide(id, { action, comment }), 'Done')
  const resend = async (takeToday = false) => {
    setBusy(true)
    try {
      const r = await api.resubmit(id, { reply, take_today: takeToday })
      toast.success(r.data?.message || 'Resent', { duration: 8000 })
      setReply(''); setStale(null); await load(); onChanged?.(); bell()
    } catch (e) {
      const x = e?.response?.data
      if (e?.response?.status === 409 && x?.take_today) setStale(x.detail)
      else toast.error(x?.detail || 'Not resent', { duration: 9000 })
    } finally {
      setBusy(false)
    }
  }
  const toggle = (k) => setOpen(o => ({ ...o, [k]: !o[k] }))
  const withdraw = () => { setSure(false); act(() => api.withdraw(id), 'Withdrawn') }
  const withdrawBtn = (what) => (sure ? (
    <span className="flex flex-wrap items-center gap-1.5 px-2 py-1 rounded border border-red-200 bg-red-50 text-red-800">
      Withdraw REQ-{id}? {what}
      <button disabled={busy} onClick={withdraw} className="px-2 py-0.5 rounded bg-red-600 text-white font-semibold hover:bg-red-700 disabled:opacity-50">Yes, withdraw</button>
      <button onClick={() => setSure(false)} className="px-2 py-0.5 rounded border border-gray-300 bg-white hover:bg-gray-50">Keep it</button>
    </span>
  ) : (
    <button disabled={busy} onClick={() => setSure(true)} className="px-3 py-1.5 rounded border border-gray-300 hover:bg-gray-50 disabled:opacity-50">Withdraw</button>
  ))

  const cellCols = [
    { key: 'MAJ_CAT', label: 'MAJ_CAT', render: r => <b>{r.MAJ_CAT}</b> },
    { key: 'COLUMN', label: 'COLUMN' },
    { key: 'OLD', label: 'MAKER SAW', value: r => r.OLD ?? 'blank' },
    { key: 'NOW', label: 'TODAY', value: r => r.NOW ?? 'blank', render: r => <span className={r.OUT_OF_DATE ? 'text-red-700 font-semibold' : ''}>{r.NOW ?? 'blank'}</span> },
    { key: 'NEW', label: 'NEW', render: r => <span className="font-semibold text-amber-700">{r.NEW}</span> },
    { key: 'VALID_FROM', label: 'FROM', value: r => dmy(r.VALID_FROM) },
    { key: 'VALID_TO', label: 'TO', value: r => (r.NO_END ? 'continue (no end)' : dmy(r.VALID_TO)) },
    { key: 'OUT_OF_DATE', label: 'CHECK', value: r => (r.WRITTEN ? '' : r.OUT_OF_DATE ? 'Changed since' : 'OK'),
      render: r => (r.WRITTEN ? <span className="text-gray-300">—</span> : r.OUT_OF_DATE ? <span className="text-red-700 font-semibold">Changed since</span> : <span className="text-emerald-700">OK</span>) },
    { key: 'WRITTEN', label: 'STATE', w: 220, value: r => (r.WRITTEN ? `Written by ${r.WRITTEN_BY} · ${stamp(r.WRITTEN_AT)}` : d?.STATUS === 'PARKED' ? 'Waiting' : d?.STATUS === 'RETURNED' ? 'Returned' : '—'),
      render: r => (r.WRITTEN ? <span className="text-emerald-700 flex items-center gap-1"><CheckCircle2 size={11} /> {r.WRITTEN_BY} · {stamp(r.WRITTEN_AT)}</span>
        : d?.STATUS === 'PARKED' ? <span className="text-amber-700 flex items-center gap-1"><Clock size={11} /> waiting</span>
          : <span className="text-gray-500">{d?.STATUS === 'RETURNED' ? 'returned' : '—'}</span>) },
    { key: 'REMARKS', label: 'ROW REMARKS', wrap: true, w: 220 },
  ]
  const apprCols = [
    { key: 'LABEL', label: 'APPROVER (NAME · MOBILE)', render: r => <b>{r.LABEL}</b> },
    ...(d?.STEPS ? [{ key: 'STEP', label: 'STEP', align: 'right', value: r => r.STEP }] : []),
    { key: 'LEVEL', label: 'LEVEL', align: 'right', value: r => `L${r.LEVEL}` },
    { key: 'PART_TEXT', label: 'APPROVES', value: r => (r.WHOLE ? 'every MAJ_CAT' : r.PART_TEXT) },
    { key: 'PART_DONE', label: 'DONE', value: r => (r.PART_DONE || (r.DONE_STEP && r.BY) ? `Approved — ${r.BY || ''}` : r.WAITING ? 'Waiting' : '—'),
      render: r => (r.PART_DONE || (r.DONE_STEP && r.BY) ? <span className="text-emerald-700 flex items-center gap-1"><CheckCircle2 size={11} /> {r.BY || 'approved'}</span>
        : r.WAITING ? <span className="text-amber-700 flex items-center gap-1"><Clock size={11} /> {r.BY ? `approved — ${r.BY}` : 'waiting'}</span>
          : <span className="text-gray-400">{d?.STATUS === 'PARKED' && r.ENTRY > (d?.STEP || 1) - 1 ? 'later step' : '—'}</span>) },
  ]
  const mailCols = [
    { key: 'AT', label: 'AT (IST)' }, { key: 'EVENT', label: 'STEP' }, { key: 'TO_LIST', label: 'TO', wrap: true, w: 240 },
    { key: 'STATUS', label: 'MAIL' }, { key: 'ERROR', label: 'WHY NOT SENT', wrap: true, w: 260 },
  ]

  const one = d?.cells?.length === 1 ? d.cells[0] : null
  const pending = (d?.approvers || []).filter(a => a.WAITING && !a.PART_DONE)
  // the parts written so far (an approval writes its MAJ_CATs at once): who, which MAJ_CATs, when
  const writtenBy = Object.values((d?.cells || []).filter(c => c.WRITTEN).reduce((m, c) => {
    const k = c.WRITTEN_BY || ''
    m[k] = m[k] || { by: c.WRITTEN_BY, at: c.WRITTEN_AT, mcs: [] }
    if (!m[k].mcs.includes(c.MAJ_CAT)) m[k].mcs.push(c.MAJ_CAT)
    return m
  }, {}))
  const writtenText = writtenBy.map(w => `${w.mcs.join(', ')} by ${w.by} · ${stamp(w.at)}`).join('; ')
  const whoCan = pending.map(a => `${a.NAME || a.LABEL} (L${a.LEVEL})`).join(' or ') || 'an admin'
  const statusLine = !d ? null
    : d.STATUS === 'PARKED' ? { tone: 'border-amber-200 bg-amber-50 text-amber-900', icon: <Clock size={13} />,
      text: <>{writtenText && <><span className="text-emerald-800">Written: {writtenText}.</span> </>}
        Waiting for <b>{(d.LEFT || []).join(', ')}</b> — {d.WAITING_FOR || whoCan}.
        {d.ENGINE_NAME && <span className="text-amber-800/80"> ({[d.SET_TEXT && `set ${d.SET_TEXT}`, d.ENGINE_NAME].filter(Boolean).join(' · ')}{d.STEPS ? `, step ${d.STEP} of ${d.STEPS}` : ''})</span>}
        {' '}A MAJ_CAT is written as soon as nothing more is needed for it.</> }
      : d.STATUS === 'APPLIED' ? { tone: 'border-emerald-200 bg-emerald-50 text-emerald-900', icon: <CheckCircle2 size={13} />,
        text: d.DIRECT ? <>Written without approval — made by {d.DIRECT} · {d.APPLIED_AT}</> : <>Approved and written by <b>{d.DECIDED_BY}</b> · {d.APPLIED_AT}</> }
        : d.STATUS === 'RETURNED' ? { tone: 'border-orange-200 bg-orange-50 text-orange-900', icon: <AlertTriangle size={13} />,
          text: <>Returned by <b>{d.RETURNED_BY}</b> · {d.RETURNED_AT}{d.RETURN_COMMENT ? <>: “{d.RETURN_COMMENT}”</> : null}
            {d.MINE ? ' — resend it as it is, or correct it on the matrix; or withdraw it.' : ' — waiting for the maker.'}
            {writtenText && <span className="text-emerald-800"> Already written (stays): {writtenText}.</span>}</> }
          : d.STATUS === 'REJECTED' ? { tone: 'border-red-200 bg-red-50 text-red-800', icon: <X size={13} />,
            text: <>Rejected by <b>{d.DECIDED_BY}</b> · {d.DECIDED_AT} — closed for good.</> }
            : { tone: 'border-gray-200 bg-gray-50 text-gray-700', icon: null, text: <>Withdrawn by the maker · {d.DECIDED_AT}</> }
  const link = (k, icon, text) => (
    <button onClick={() => toggle(k)} className={`flex items-center gap-1 ${open[k] ? 'text-indigo-700 font-semibold' : 'text-gray-600 hover:text-gray-900'}`}>
      {open[k] ? <ChevronDown size={12} /> : <ChevronRight size={12} />}{icon}{text}
    </button>
  )

  return (
    <div className="fixed inset-0 z-[70] bg-black/30 flex items-center justify-center p-2 sm:p-4">
      <div className="bg-white rounded-lg shadow-2xl w-full max-w-4xl max-h-[92vh] flex flex-col text-xs">
        <div className="flex flex-wrap items-center gap-2 px-4 py-3 border-b border-gray-100">
          <span className="font-semibold text-gray-800 text-sm">REQ-{id}</span>
          {d && <span className={`px-1.5 py-0.5 rounded text-[11px] font-semibold ${STATUS_TONE[d.STATUS] || 'bg-gray-100'}`}>
            {STATUS_TEXT[d.STATUS] || d.STATUS}{d.STATUS === 'PARKED' && writtenBy.length ? ' · part written' : ''}{(d.ROUND || 1) > 1 ? ` · round ${d.ROUND}` : ''}</span>}
          {d && <span className="text-gray-500">by {d.CREATED_NAME || d.CREATED_BY} · {stamp(d.SUBMITTED_AT)}</span>}
          <button onClick={onClose} className="ml-auto" aria-label="Close"><X size={15} className="text-gray-400" /></button>
        </div>
        {!d ? <div className="p-6 flex items-center gap-2 text-gray-500"><Loader2 size={14} className="animate-spin" /> Reading…</div> : (
          <div className="px-4 py-3 overflow-auto space-y-3">
            <div className="grid gap-2 sm:grid-cols-3">
              <Box label="Change" sub={one ? null : `${d.COLUMNS || ''}${d.OUT_OF_DATE ? ` · ${d.OUT_OF_DATE} changed since` : ''}`}>
                {one ? <><b>{one.MAJ_CAT} · {one.COLUMN}</b> <span className="text-gray-500">{one.NOW ?? 'blank'}</span> → <b className="text-amber-700">{one.NEW}</b>{' '}
                  {one.OUT_OF_DATE ? <span className="text-red-700 font-semibold">changed since</span> : <span className="text-emerald-700">OK</span>}</>
                  : <b>{fmt(d.CELLS)} cells on {fmt(d.MAJ_CATS)} MAJ_CATs</b>}
              </Box>
              <Box label="When" sub={d.VALID_TO ? `old value back ${dmy(nextDay(d.VALID_TO))}` : d.HAS_CONTINUE && d.VALID_FROM ? 'stays (Continue)' : null}>{whenOf(d)}</Box>
              <Box label="Remarks" sub={d.SOURCE === 'UPLOAD' ? `from file ${d.FILE_NAME || ''}` : 'from screen'}>
                <span title={d.REMARKS || ''}>{d.REMARKS || <span className="text-gray-400">none</span>}</span>
              </Box>
            </div>
            <div className={`flex items-start gap-1.5 p-2 rounded border ${statusLine.tone}`}>{statusLine.icon}<div>{statusLine.text}</div></div>
            {d.OUT_OF_DATE > 0 && ['PARKED', 'RETURNED'].includes(d.STATUS) && (
              <div className="p-2 rounded border border-red-200 bg-red-50 text-red-700 flex items-center gap-1">
                <AlertTriangle size={13} /> {d.OUT_OF_DATE} cell(s) changed in the table since it was made (or a To date passed)
                {d.STATUS === 'PARKED' ? ' — approving is refused; return it to the maker.' : ' — take today\'s values or correct it.'}
              </div>
            )}
            <div>
              <div className="text-[11px] text-gray-500 mb-1">Trail</div>
              <Timeline log={d.log || []} />
            </div>
            <div className="flex flex-wrap gap-x-4 gap-y-1 pt-1 border-t border-gray-100">
              {link('cells', null, `Cells (${d.cells.length})${d.cells_hidden ? ` · ${d.cells_hidden} outside your scope` : ''}`)}
              {d.approvers?.length > 0 && link('approvers', <Users size={11} />, `Approvers and parts (${d.approvers.length})`)}
              {d.mails?.length > 0 && link('mails', <Mail size={11} />, `Mails (${d.mails.length})`)}
            </div>
            {open.cells && (
              <GhTable id="req-cells" slim prefsPrefix={PREFS} exportPage={PAGE} rows={d.cells} columns={cellCols}
                rowKey={r => `${r.MAJ_CAT}|${r.COLUMN}`} maxHeight="30vh" csvName={`REQ-${id}_cells`}
                rowClass={r => (r.OUT_OF_DATE ? 'bg-red-50/60' : '')} />
            )}
            {open.approvers && (
              <GhTable id="req-approvers" slim prefsPrefix={PREFS} exportPage={PAGE} rows={d.approvers} columns={apprCols}
                rowKey={r => r.MOBILE} maxHeight="24vh" csvName={`REQ-${id}_approvers`} />
            )}
            {open.mails && (
              <GhTable id="req-mails" slim prefsPrefix={PREFS} exportPage={PAGE} rows={d.mails} columns={mailCols} rowKey={r => r.ID}
                maxHeight="24vh" csvName={`REQ-${id}_mails`} />
            )}
          </div>
        )}
        {d && (
          <div className="px-4 py-3 border-t border-gray-100 space-y-2">
            {d.STATUS === 'PARKED' && canApprove && (d.CAN_DECIDE || d.CAN_RETURN) && (
              <div className="flex flex-wrap items-center gap-2">
                <input value={comment} onChange={e => setComment(e.target.value)} maxLength={900}
                  placeholder="Comment (needed to return or reject)" aria-label="Comment"
                  className="flex-1 min-w-[220px] border border-gray-300 rounded px-2 py-1.5 focus:outline-none focus:border-indigo-400" />
                {d.CAN_DECIDE && (
                  <button disabled={busy} onClick={() => decide('APPROVE')}
                    className="px-3 py-1.5 rounded bg-emerald-600 text-white font-semibold hover:bg-emerald-700 disabled:opacity-50">
                    {d.YOUR_PART_N && d.YOUR_PART_N < (d.LEFT?.length || 0) ? `Approve and write your part (${d.YOUR_PART})` : 'Approve and write'}
                  </button>
                )}
                <button disabled={busy || comment.trim().length < 3} onClick={() => decide('RETURN')}
                  title="Sends the whole request back to the maker" className="px-3 py-1.5 rounded border border-amber-300 text-amber-800 font-semibold hover:bg-amber-50 disabled:opacity-50">Return</button>
                <button disabled={busy || comment.trim().length < 3} onClick={() => decide('REJECT')}
                  title="Closes it for good" className="px-3 py-1.5 rounded border border-red-300 text-red-700 font-semibold hover:bg-red-50 disabled:opacity-50">Reject</button>
                {busy && <Loader2 size={13} className="animate-spin text-gray-500" />}
              </div>
            )}
            {d.STATUS === 'PARKED' && !(canApprove && (d.CAN_DECIDE || d.CAN_RETURN)) && !d.MINE && d.WHY_NOT && (
              <div className="text-gray-500">{d.WHY_NOT}</div>
            )}
            {d.STATUS === 'PARKED' && d.MINE && (
              <div className="flex items-center gap-2">
                <span className="text-gray-500 flex-1">Waiting for the approvers — you can withdraw it while it waits.</span>
                {withdrawBtn("The approvers' links stop working.")}
              </div>
            )}
            {d.CAN_RESEND && (
              <>
                {stale && (
                  <div className="p-2 rounded border border-red-200 bg-red-50 text-red-700 flex flex-wrap items-center gap-2">
                    <AlertTriangle size={13} /> {stale}
                    <button disabled={busy || reply.trim().length < 3} onClick={() => resend(true)}
                      className="px-2 py-1 rounded bg-red-600 text-white font-semibold hover:bg-red-700 disabled:opacity-50">Take today's values and resend</button>
                  </div>
                )}
                <div className="flex flex-wrap items-center gap-2">
                  <input value={reply} onChange={e => setReply(e.target.value)} maxLength={900}
                    placeholder="Reply to the approver (needed to resend)" aria-label="Reply to the approver"
                    className="flex-1 min-w-[220px] border border-gray-300 rounded px-2 py-1.5 focus:outline-none focus:border-indigo-400" />
                  <button disabled={busy || reply.trim().length < 3} onClick={() => resend(false)}
                    className="px-3 py-1.5 rounded bg-indigo-600 text-white font-semibold hover:bg-indigo-700 disabled:opacity-50">Resend as it is</button>
                  <button disabled={busy} onClick={() => onEditOnMatrix?.(d)}
                    className="px-3 py-1.5 rounded border border-indigo-300 text-indigo-700 font-semibold hover:bg-indigo-50 disabled:opacity-50">Edit on the matrix</button>
                  {withdrawBtn('It closes for good.')}
                  {busy && <Loader2 size={13} className="animate-spin text-gray-500" />}
                </div>
                <div className="text-gray-500">Resending keeps REQ-{id}; every MAJ_CAT is approved again (round {(d.ROUND || 1) + 1}).</div>
              </>
            )}
          </div>
        )}
      </div>
    </div>
  )
}

// ── who approves (read-only: Settings › Approvals) ──────────────────────────
export function WhoApprovesTab({ canSettings }) {
  return (
    <WhoApproves load={api.levels} module="GRID_HIER" scopeWord="column" page={PAGE} prefsPrefix={PREFS}
      csvName="grid_hierarchy_who_approves" canSettings={canSettings}
      rightText={<>Approvers need the <b>Approve / return / reject</b> right on Grid Hierarchy and a data scope over the request's MAJ_CATs; someone whose scope holds only some MAJ_CATs approves those, and they are written as soon as nothing more is needed for them.</>} />
  )
}
