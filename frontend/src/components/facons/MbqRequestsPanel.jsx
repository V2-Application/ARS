/**
 * FA & CONS › MBQ Master › upload requests (2026-11-20, meeting point 3 / SN 200 + FC-06): an MBQ upload is
 * checked (stores must be in the store master, refs in the product master), can be downloaded, and goes for
 * approval; someone else with "Approve uploads" approves (it is written then) or rejects it with a note.
 * The list is a GhTable (Table Standard).
 */
import { useEffect, useMemo, useState } from 'react'
import { CheckCircle2, XCircle, Download, RefreshCw, History } from 'lucide-react'
import toast from 'react-hot-toast'
import { faConsAPI } from '@/services/api'
import useAuthStore from '@/store/authStore'
import { GhTable, saveBlob } from '@/components/reports/GhTable'
import { fmtDateTime } from '@/utils/istTime'
import { FcModal, LoadError, errText } from '@/components/facons/FcUi'

const PAGE = 'PAGE_FA_MBQ_MASTER'
const ST = { SUBMITTED: 'bg-amber-100 text-amber-800', APPROVED: 'bg-green-100 text-green-800', REJECTED: 'bg-red-50 text-red-700', PARTIAL: 'bg-red-100 text-red-700', APPLYING: 'bg-gray-100 text-gray-700' }
const fmtDT = v => fmtDateTime(v, { seconds: false, fallback: '' })

export default function MbqRequestsPanel({ refreshKey, onApplied }) {
  const can = useAuthStore(s => s.can)
  const canApprove = can(PAGE, 'APPROVE')
  const canExport = can(PAGE, 'EXPORT')
  const [items, setItems] = useState(null)
  const [dlg, setDlg] = useState(null)
  const [note, setNote] = useState('')
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState(null)                // the list failed: said, not hidden (it hid like an empty list)
  const load = () => faConsAPI.mbqRequests().then(({ data }) => { setItems(data.data.items || []); setErr(null) })
    .catch(e => { setItems([]); setErr(errText(e)) })
  useEffect(() => { load() }, [refreshKey])

  const decide = async (r, decision) => {
    setBusy(true)
    try {
      const { data } = await faConsAPI.mbqDecide(r.id, decision, note)
      toast.success(data.message); setDlg(null); setNote(''); load(); if (decision === 'APPROVE') onApplied?.()
    } catch (e) { toast.error(e.response?.data?.detail || 'Failed') } finally { setBusy(false) }
  }
  const download = async (r) => {
    try { saveBlob(await faConsAPI.mbqRequestDownload(r.id), `facons_mbq_request_${r.id}.xlsx`) } catch { toast.error('Download failed') }
  }
  const columns = useMemo(() => [
    { key: 'id', label: 'REQUEST', value: r => `#${r.id}` },
    { key: 'status', label: 'STATUS', render: r => <span className={`text-[11px] px-1.5 py-0.5 rounded ${ST[r.status] || ''}`}>{r.status}</span> },
    { key: 'filename', label: 'FILE' },
    { key: 'created', label: 'NEW', align: 'right' },
    { key: 'updated', label: 'CHANGED', align: 'right' },
    { key: 'unchanged', label: 'UNCHANGED', align: 'right' },
    { key: 'fa', label: 'FA', align: 'right' },
    { key: 'cons', label: 'CONS', align: 'right' },
    { key: 'reason', label: 'REASON', wrap: true },
    { key: 'created_by', label: 'UPLOADED BY' },
    { key: 'created_at', label: 'UPLOADED (IST)', value: r => fmtDT(r.created_at) },
    { key: 'decided', label: 'DECIDED', value: r => (r.decided_by ? `${r.decided_by} · ${fmtDT(r.decided_at)}` : '') },
    { key: 'decision_note', label: 'NOTE', wrap: true },
    { key: 'act', label: '', nofilter: true, noexport: true, render: r => (
      <span className="flex gap-2 text-xs whitespace-nowrap">
        {canExport && <button onClick={() => download(r)} className="text-primary-700 hover:underline inline-flex items-center gap-0.5"><Download size={11} /> Rows</button>}
        {r.status === 'SUBMITTED' && canApprove && <>
          {/* user 2026-12-01 "Approver's own: direct": whoever has Approve uploads may approve any waiting upload, their own
              too (their new uploads are written at once; this is for one sent before that rule) */}
          <button onClick={() => { setNote(''); setDlg({ r, d: 'APPROVE' }) }} className="text-green-700 hover:underline inline-flex items-center gap-0.5"><CheckCircle2 size={11} /> Approve</button>
          <button onClick={() => { setNote(''); setDlg({ r, d: 'REJECT' }) }} className="text-red-600 hover:underline inline-flex items-center gap-0.5"><XCircle size={11} /> Reject</button>
        </>}
      </span>) },
  ], [canApprove, canExport])   // eslint-disable-line react-hooks/exhaustive-deps

  // user 2026-12-01: "MBQ uploads for approval list only pending not all. rest of in history"
  const [histOpen, setHistOpen] = useState(false)
  const pending = useMemo(() => (items || []).filter(r => r.status === 'SUBMITTED'), [items])
  const done = useMemo(() => (items || []).filter(r => r.status !== 'SUBMITTED'), [items])
  if (err !== null) return <LoadError what="MBQ uploads for approval" why={err} onRetry={load} />
  if (!items?.length) return null
  return (
    <div className="card p-3 space-y-2">
      <div className="flex flex-wrap items-center gap-2 text-sm font-semibold">
        MBQ uploads for approval {pending.length > 0
          ? <span className="text-[11px] px-1.5 py-0.5 rounded bg-amber-100 text-amber-800">{pending.length} waiting</span>
          : <span className="text-[11px] font-normal text-gray-500">none waiting</span>}
        <span className="text-[10px] font-normal text-gray-500">Approved by anyone with MBQ Master › Approve uploads. An upload by an approver or an Admin / Super Admin is written at once (admins are told).</span>
        <span className="ml-auto flex items-center gap-2">
          <button onClick={() => setHistOpen(true)} disabled={!done.length} className="btn-secondary btn-sm flex items-center gap-1"
            title="Approved, rejected and partly written uploads"><History size={12} /> History ({done.length.toLocaleString('en-IN')})</button>
          <button onClick={load} className="btn-secondary btn-sm flex items-center gap-1"><RefreshCw size={12} /> Refresh</button>
        </span>
      </div>
      {pending.length > 0 && (
        <GhTable id="mbqRequests" prefsPrefix="faConsMbq.table." exportPage={PAGE} rows={pending} columns={columns} rowKey={r => r.id}
          csvName="facons_mbq_requests_waiting" compact maxHeight="30vh" defaultHidden={['decided', 'decision_note']} />)}
      {histOpen && (
        <FcModal width={1100} onClose={() => setHistOpen(false)} bodyClass="p-3 space-y-2" title="MBQ upload history · decided requests">
          <GhTable id="mbqRequestsHistory" prefsPrefix="faConsMbq.table." exportPage={PAGE} displayFrom="mbqRequests" slim rows={done}
            columns={columns} rowKey={r => r.id} csvName="facons_mbq_requests_history" maxHeight="65vh"
            defaultSort={{ key: 'id', dir: 'desc' }} emptyText="No decided uploads yet" />
        </FcModal>)}
      {dlg && (
        <FcModal width={440} busy={busy} onClose={() => setDlg(null)} title={`${dlg.d === 'APPROVE' ? 'Approve' : 'Reject'} MBQ request #${dlg.r.id}`}>
          <div>{dlg.d === 'APPROVE' ? `${dlg.r.created} new and ${dlg.r.updated} changed row(s) are written to the MBQ master now.` : 'The uploader sees your note; nothing is written.'}</div>
          <textarea id="mbq-req-note" rows={2} className="input !text-xs" placeholder={dlg.d === 'APPROVE' ? 'Note (optional)' : 'Note (at least 5 characters)'} value={note} onChange={e => setNote(e.target.value)} autoFocus />
          <div className="flex justify-end gap-2">
            <button onClick={() => setDlg(null)} disabled={busy} className="btn-secondary btn-sm">Back</button>
            <button disabled={busy || (dlg.d === 'REJECT' && note.trim().length < 5)} onClick={() => decide(dlg.r, dlg.d)} className={`btn-sm ${dlg.d === 'APPROVE' ? 'btn-primary' : 'btn-danger'}`}>{busy ? 'Working…' : dlg.d === 'APPROVE' ? 'Approve' : 'Reject'}</button>
          </div>
        </FcModal>
      )}
    </div>
  )
}
