/**
 * ArchSourcePicker — "Data source" for a back-dated run (Super Admin only).
 *
 * MSA Stock Calculation and Grid Builder read live tables that Get Data replaces every
 * day (ET_MSA_STK, ET_STORE_STOCK). With Keep archive on, Get Data keeps a dated copy of
 * each load in <TABLE>__ARCH. A super admin picks one copy here; the run then reads it
 * instead of the live table (backend: services/arch_source.py — the API refuses
 * everyone else with 403). The choice is per page visit, never saved: reload = Live.
 *
 * Props:
 *   loadCopies(refresh)  → promise of the API answer { sources: [{table, archive, copies}], live_inputs }
 *   value                 archive date (yyyy-mm-dd, the Get Data run day) or '' for live
 *   onChange(date, copy)  date '' = live; copy = { snap_date, rows, data_from, data_to, archived_at }
 *   disabled              e.g. while a run is going
 */
import { useEffect, useState } from 'react'
import { Archive, RefreshCw, AlertTriangle } from 'lucide-react'
import { fmtDate, fmtDateTime } from '@/utils/istTime'

export const fmtRows = (n) => {
  const v = Number(n) || 0
  if (v >= 1e7) return `${(v / 1e7).toFixed(2)} Cr`
  if (v >= 1e5) return `${(v / 1e5).toFixed(1)} L`
  return v.toLocaleString('en-IN')
}

export default function ArchSourcePicker({ loadCopies, value = '', onChange, disabled = false }) {
  const [info, setInfo] = useState(null)       // { sources, live_inputs }
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState('')

  const load = (refresh = false) => {
    setBusy(true)
    setErr('')
    return loadCopies(refresh)
      .then(res => setInfo(res.data?.data || null))
      .catch(e => setErr(e.response?.data?.detail || e.message))
      .finally(() => setBusy(false))
  }
  useEffect(() => { load(false) }, [])         // eslint-disable-line react-hooks/exhaustive-deps

  const src = info?.sources?.[0]
  const copies = src?.copies || []
  const picked = copies.find(c => c.snap_date === value) || null
  const stockDay = (c) => c.data_from && c.data_to && c.data_from !== c.data_to
    ? `${fmtDate(c.data_from)} – ${fmtDate(c.data_to)}` : fmtDate(c.data_to || c.data_from)

  return (
    <div className={`rounded-lg border p-2.5 space-y-2 ${value ? 'border-amber-300 bg-amber-50' : 'border-gray-200 bg-gray-50'}`}>
      <div className="flex items-center gap-2">
        <Archive size={14} className={value ? 'text-amber-600' : 'text-gray-500'} />
        <label className="label !mb-0">Data source</label>
        <span className="text-[9px] font-semibold uppercase tracking-wide px-1.5 py-0.5 rounded bg-gray-200 text-gray-600">Super Admin</span>
        <button type="button" className="ml-auto text-gray-500 hover:text-primary-600 disabled:opacity-40"
          title="Read the archive copies again" onClick={() => load(true)} disabled={busy}>
          <RefreshCw size={12} className={busy ? 'animate-spin' : ''} />
        </button>
      </div>
      <select
        className="input"
        value={value}
        disabled={disabled || busy}
        onChange={e => {
          const d = e.target.value
          onChange?.(d, copies.find(c => c.snap_date === d) || null)
        }}
      >
        <option value="">Live — today's {src?.table || 'table'}</option>
        {copies.map(c => (
          <option key={c.snap_date} value={c.snap_date}>
            Back date · copy of {fmtDate(c.snap_date)} · stock {stockDay(c)} · {fmtRows(c.rows)} rows
          </option>
        ))}
      </select>
      {busy && !info && <p className="text-[10px] text-gray-500">Reading the archive copies…</p>}
      {err && <p className="text-[10px] text-red-600">{err}</p>}
      {info && !copies.length && !busy && (
        <p className="text-[10px] text-gray-500">
          No archive copies of {src?.table}. Turn on Keep archive for its job in Get Data › Sync Jobs.
        </p>
      )}
      {picked && (
        <div className="text-[10px] text-amber-800 space-y-1">
          <div className="flex items-start gap-1.5 font-semibold">
            <AlertTriangle size={12} className="mt-px shrink-0" />
            <span>
              Back-dated run: {src.table} is read from {src.archive}, copy of {fmtDate(picked.snap_date)}
              {' '}(stock date {stockDay(picked)}, {fmtRows(picked.rows)} rows, copied {fmtDateTime(picked.archived_at, { seconds: false })}).
            </span>
          </div>
          {!!info.live_inputs?.length && (
            <table className="w-full text-[10px]" data-hn-skip>
              <thead><tr><th className="text-left font-semibold">Still read live (no archive)</th></tr></thead>
              <tbody>
                {info.live_inputs.map(x => <tr key={x}><td>{x}</td></tr>)}
              </tbody>
            </table>
          )}
          <p>Results are saved like a normal run's, so Listing reads them until the next normal run.</p>
        </div>
      )}
    </div>
  )
}
