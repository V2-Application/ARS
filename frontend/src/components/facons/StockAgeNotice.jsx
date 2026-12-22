/**
 * FA & CONS stock age notice (user 2026-11-27): when the stock in use is older than day-1
 * (Allocation rules › "Ask when stock is older than"), say so and say whether a new Calculate
 * would help — only when the source now holds newer stock or Get Data reloaded it after the
 * run; otherwise the newer stock has to come from Get Data first. Same text as the header bell.
 *
 * <StockAgeNotice streams={['FA']} onCalc={s => …} />   — onCalc: a Calculate button (Stock & MSA)
 * <StockAgeNotice streams={['FA','CONS']} link />       — a "Stock & MSA" link instead (Allocation)
 * `fresh` may be passed in (the page loads it with useStockFreshness), else it is read here.
 */
import { Link } from 'react-router-dom'
import { useCallback, useEffect, useState } from 'react'
import { AlertTriangle, Info, Play } from 'lucide-react'
import { faConsAPI } from '@/services/api'
import { fmtDay } from '@/components/facons/stockAge'

export function useStockFreshness(enabled = true) {
  const [fresh, setFresh] = useState(null)
  const reload = useCallback((refresh = false) =>
    faConsAPI.stockFreshness(refresh).then(({ data }) => setFresh(data.data)).catch(() => setFresh(null)), [])
  useEffect(() => { if (enabled) reload() }, [reload, enabled])
  return [fresh, reload]
}

const when = (v) => {
  const m = String(v || '').match(/^(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2})/)
  return m ? `${fmtDay(m[1])} ${m[2]}` : '—'
}

export default function StockAgeNotice({ streams, fresh, onCalc, link = false, canRun = true, busy = false }) {
  const [own] = useStockFreshness(fresh === undefined)
  const f = fresh === undefined ? own : fresh
  if (!f) return null
  const show = (f.items || []).filter(it => streams.includes(it.stream) && (it.old || it.run_needed))
  if (!show.length) return null
  return (
    <div className="space-y-1.5">
      {show.map(it => {
        const need = it.run_needed
        return (
          <div key={it.stream} className={`rounded-lg border px-3 py-2 text-[11px] flex flex-wrap items-start gap-x-3 gap-y-1 ${need ? 'border-amber-300 bg-amber-50 text-amber-900' : 'border-sky-200 bg-sky-50 text-sky-900'}`}>
            {need ? <AlertTriangle size={14} className="mt-0.5 shrink-0" /> : <Info size={14} className="mt-0.5 shrink-0" />}
            <div className="flex-1 min-w-[16rem]">
              <div className="font-semibold">{it.title}</div>
              <div className="mt-0.5">
                <span className={`mr-1.5 px-1.5 py-0.5 rounded font-semibold text-white ${need ? 'bg-amber-600' : 'bg-sky-600'}`}>{need ? 'Run needed' : 'No need to run yet'}</span>
                {it.why}
              </div>
              <div className="mt-1 text-[10px] opacity-80">
                Source now: {(f.sources || []).map(s => `${s.table} ${fmtDay(s.newest_date)}${s.loaded_at ? ` (loaded ${when(s.loaded_at)}${s.job ? `, ${s.job}` : ''})` : ''}`).join(' · ')}
                {it.calculated_at && <> · this run calculated {when(it.calculated_at)}</>} · times IST
              </div>
            </div>
            {need && onCalc && (
              <button onClick={() => onCalc(it.stream)} disabled={busy || !canRun} className="btn-primary btn-sm flex items-center gap-1.5 shrink-0"
                title={canRun ? 'Calculates FA and CONS together, on the latest stock date' : "Needs 'Calculate' on Stock & MSA (Settings › Roles)"}>
                <Play size={13} /> Calculate FA + CONS</button>)}
            {link && <Link to={`/fa-cons/stock?stream=${it.stream}`} className="text-primary-700 hover:underline shrink-0">Stock &amp; MSA</Link>}
          </div>
        )
      })}
    </div>
  )
}
