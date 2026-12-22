/**
 * Who approves a module's changes — read-only (edited in Settings › Approvals, ApprovalsPage.jsx): the
 * module's rows in order, each with its condition, approval set, engine, start level and the set's levels
 * with their people (Name (mobile)). Used by CONT% Plan and Grid Hierarchy ("Who approves" tab).
 *
 * access: export-open — GhTable with exportPage = the module's page shows Export ▾ only with can(page, 'EXPORT').
 */
import { useEffect, useState } from 'react'
import { Loader2 } from 'lucide-react'
import toast from 'react-hot-toast'
import { GhTable } from '@/components/reports/GhTable'

export default function WhoApproves({ load, module, scopeWord, rightText, page, prefsPrefix, csvName, canSettings }) {
  const [rows, setRows] = useState(null)
  useEffect(() => {
    load().then(r => setRows(r.data.data)).catch(e => { toast.error(e?.response?.data?.detail || 'Could not read who approves'); setRows([]) })
  }, [])   // eslint-disable-line react-hooks/exhaustive-deps
  const cols = [
    { key: 'SORT', label: 'ROW', align: 'right' },
    { key: 'WHEN_TEXT', label: 'WHEN', render: r => <b>{r.WHEN_TEXT}</b> },
    { key: 'SET_CODE', label: 'SET', value: r => (r.SET_CODE ? `${r.SET_CODE} · ${r.SET_NAME}` : ''), render: r => (r.SET_CODE ? <span><b>{r.SET_CODE}</b> · {r.SET_NAME}</span> : <span className="text-gray-400">—</span>) },
    { key: 'ENGINE_NAME', label: 'ENGINE' },
    { key: 'FROM_LEVEL', label: 'FROM LEVEL', align: 'right', value: r => (r.SET_CODE ? r.FROM_LEVEL : '') },
    { key: 'LEVELS', label: 'LEVELS AND APPROVERS (NAME · MOBILE)', w: 420, value: r => (r.LEVELS || []).map(l => `L${l.LEVEL} ${l.NAME}: ${l.PEOPLE.join(', ')}`).join(' | '),
      render: r => (
        <span className="flex flex-col gap-0.5">
          {(r.LEVELS || []).map(l => (
            <span key={l.LEVEL} className={l.LEVEL < r.FROM_LEVEL ? 'text-gray-400' : ''}>
              <b>L{l.LEVEL} {l.NAME}</b>: {l.PEOPLE.join(', ') || <span className="text-rose-700">nobody</span>}
            </span>
          ))}
          {!(r.LEVELS || []).length && <span className="text-gray-400">no approval needed</span>}
        </span>
      ) },
    { key: 'ACTIVE', label: 'ON', value: r => (r.ACTIVE ? 'Yes' : 'No'), render: r => (r.ACTIVE ? <span className="text-emerald-700 font-semibold">On</span> : <span className="text-gray-400">Off</span>) },
  ]
  return (
    <div className="space-y-3 text-xs">
      <div className="rounded border border-gray-200 bg-slate-50 px-3 py-2 text-gray-700 space-y-1 max-w-4xl">
        <div><b>Who approves a change is set in Settings › Approvals</b>{canSettings && <> — <a href={`/settings/approvals?tab=mapping&module=${module}`} className="text-indigo-700 hover:underline">open it</a></>}. The <b>first row from the top</b> whose {scopeWord} and condition fit the change decides: it names an <b>approval set</b> (levels 1 … top, employees by mobile) and an <b>engine</b> — Any one above (one approval from anyone at a level above the maker's own), Step by step (each level in turn), All approve (every level, any order) or No approval.</div>
        <div>{rightText} <b>Return or reject</b> by any one of them sends back the whole request; after a decision the maker and the other approvers get a mail saying who decided. The top person of a set writes their own change at once (the admins are told); <b>Admin and Super Admin</b> approve anything, and their own change is written at once.</div>
      </div>
      {!rows ? <div className="flex items-center gap-2 text-gray-500"><Loader2 size={14} className="animate-spin" /> Reading…</div> : (
        <GhTable id="levels" prefsPrefix={prefsPrefix} exportPage={page} rows={rows} columns={cols} rowKey={r => r.SORT}
          maxHeight="55vh" csvName={csvName} rowClass={r => (r.ACTIVE ? '' : 'opacity-60')}
          emptyText={`Nothing set up — requests cannot be submitted until Settings › Approvals has a row for this page (admins can still change values).`} />
      )}
    </div>
  )
}
