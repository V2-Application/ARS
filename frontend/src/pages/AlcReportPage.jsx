/**
 * Reports › ALC Report — the "MR-ST-MJ-ALC-GAP-REPORT" Excel workbook (\\file\…\01-ALC MRST\00-ST-MJ\<MON-YY>\<DD>)
 * as a live page: the same sheets as tabs (DASHBOARD, DIV-SUMMARY, 01-ST-ONE-LINER, 02-ST-MJ, 03-CO-MJ,
 * 04-CO-ART, GEN-CLR, VAR-MSA), the same header words, column groups in the Excel's header colours and the
 * same formulas — worked out from the latest approved Listing & Alloc run (backend services/alc_report.py;
 * every column's words, group, colour, formula and hover in services/alc_report_spec.py — the page draws
 * every tab from it).
 *
 *   Stock SLOCs   not columns: the hover of TTL ST-STK-Q lists every SLOC / part of the grid (a new SLOC
 *                 shows by itself). The RDC splits (DH24 / DW01 …) of ALC-Q, hold and MSA are in the hover
 *                 of their total (user, 2026-11-17).
 *   02-ST-MJ      258k rows: one sub-division at a time (Division box, with row counts); a gap or a count
 *                 opens just its rows over every division.
 *   Counts        a count of stores / MAJ_CATs / sizes > 0 opens its rows (Table Standard 7.7); ST-CD, MJ,
 *                 GEN-ARTICLE, COLOR are links to their rows (7.4); DASHBOARD counts open the gap's rows.
 *   TOTAL row     the shown rows (the Excel's SUBTOTAL row); a % is sum ÷ sum (e.g. ST STK ÷ ALC MBQ).
 * Every table is the shared GhTable (filters cascade, < ≤ > ≥, Columns, Display, CSV with Export).
 * URL: ?tab=&div=&gap_col=&gap_val=&drill=&werks=&maj_cat=&comb=
 */
import { useState, useEffect, useMemo, useCallback, useRef } from 'react'
import { useSearchParams } from 'react-router-dom'
import { FileSpreadsheet, RefreshCw, Loader2, X, Info, ArrowLeft, Download, FileText } from 'lucide-react'
import toast from 'react-hot-toast'
import { alcReportAPI } from '../services/api'
import useAuthStore from '@/store/authStore'
import ScopeNote from '@/components/rls/ScopeNote'
import { GhTable, Fig, Kpi, fmt, saveBlob } from '@/components/reports/GhTable'
import { FloatCard, HoverTable } from '@/components/reports/HoverTable'
import { fmtDateTime } from '@/utils/istTime'

const PAGE = 'PAGE_ALC_REPORT'   // its VIEW code; Rebuild (RUN) and Export in backend access_pages/reports.py
const PREFS = 'alcReport.table.'

// the Excel's header fills (alc_report_spec band colours)
const BAND_CLS = {
  blue:   { head: 'bg-[#DDEBF7] text-slate-800', th: 'bg-[#DDEBF7] text-slate-700', line: 'border-l-slate-400' },
  pink:   { head: 'bg-[#FF99CC] text-slate-900', th: 'bg-[#FFCCE5] text-slate-700', line: 'border-l-slate-400' },
  green:  { head: 'bg-[#92D050] text-slate-900', th: 'bg-[#D8EFC4] text-slate-700', line: 'border-l-slate-400' },
  yellow: { head: 'bg-[#FFFF00] text-slate-900', th: 'bg-[#FFFFB3] text-slate-700', line: 'border-l-slate-400' },
  cyan:   { head: 'bg-[#00FFFF] text-slate-900', th: 'bg-[#CCFFFF] text-slate-700', line: 'border-l-slate-400' },
  orange: { head: 'bg-[#FFC000] text-slate-900', th: 'bg-[#FFE699] text-slate-700', line: 'border-l-slate-400' },
  grey:   { head: 'bg-[#D9E1F2] text-slate-800', th: 'bg-[#D9E1F2] text-slate-700', line: 'border-l-slate-400' },
}
// gap words: a problem (red chip) / a note (amber) / fine (grey)
const GAP_BAD = new Set(['GAP', 'ALC NOT DONE', 'EXCESS ALC', 'MSA STK AVAILABLE VS STORE SHORT (ST_MAJ)', 'LOW-FR%', 'HIGH-FR%',
  'ZERO ALLOC', 'SHORT DUE TO MSA', 'LOW MSA', 'OPTION SHORT', 'BGT DISP IS ZERO', 'MANUAL ALC'])
const GAP_NOTE = new Set(['INSTALLED/ALC-FIX-NOT-GIVEN', 'MANUAL REVIEW', 'IN-ACT-NO ALC'])
const LINK_DRILL = {   // key cells that open their rows (Table Standard 7.4)
  st_mjs: { args: ['werks:WERKS'], what: (r) => `MAJ_CATs of store ${r.WERKS}` },
  mj_stores: { args: ['maj_cat:MAJ_CAT'], what: (r) => `Stores of ${r.MAJ_CAT}` },
  art_sizes: { args: ['comb:COMB'], what: (r) => `Sizes of ${r.GEN_ART_NUMBER} ${r.CLR}` },
}

const num = (v) => (typeof v === 'number' ? v : Number(v) || 0)
const isZero = (v) => v == null || v === '' || num(v) === 0
const dec = (v) => (v == null || v === '' ? '' : num(v).toLocaleString('en-IN', { maximumFractionDigits: 2 }))

// rows sent as columns → row objects
function toRows(block) {
  if (!block) return []
  const keys = Object.keys(block.cols || {})
  const out = new Array(block.n)
  for (let i = 0; i < block.n; i++) {
    const r = { _i: i }
    for (const k of keys) r[k] = block.cols[k][i]
    out[i] = r
  }
  return out
}

function argsOf(spec, row) {
  const p = {}
  for (const a of spec || []) {
    const [name, field] = a.split(':')
    p[name] = row[field]
  }
  return p
}

export default function AlcReportPage() {
  const can = useAuthStore(s => s.can)
  const canRun = can(PAGE, 'RUN')
  const canExport = can(PAGE, 'EXPORT')   // GhTable shows Export ▾ (CSV) only with it
  const [sp, setSp] = useSearchParams()
  const view = useMemo(() => Object.fromEntries([...sp.entries()]), [sp])
  const tab = view.tab || 'dashboard'
  const [status, setStatus] = useState(null)
  const [data, setData] = useState(null)          // { tab, spec, rows, divisions, div, filter, run, built_at }
  const [loading, setLoading] = useState(false)
  const [hov, setHov] = useState(null)             // { at, hover, row }
  const [showMissing, setShowMissing] = useState(false)
  const [tileFilter, setTileFilter] = useState({})
  const [dl, setDl] = useState(null)              // Download ▾ open / which file is being made
  const reqId = useRef(0)

  const go = useCallback((next) => {
    const p = {}
    Object.entries(next).forEach(([k, v]) => { if (v != null && v !== '') p[k] = String(v) })
    setSp(p)
    setTileFilter({})
  }, [setSp])

  const loadStatus = useCallback(async () => {
    try {
      const r = await alcReportAPI.status()
      setStatus(r.data?.data || null)
      return r.data?.data
    } catch (e) {
      toast.error(e?.response?.data?.detail || 'Could not read the ALC Report status')
      return null
    }
  }, [])

  const loadTab = useCallback(async () => {
    const id = ++reqId.current
    setLoading(true)
    try {
      const params = {}
      ;['div', 'gap_col', 'gap_val', 'drill', 'werks', 'maj_cat', 'comb'].forEach(k => { if (view[k]) params[k] = view[k] })
      const r = await alcReportAPI.tab(tab, params)
      if (id !== reqId.current) return
      const d = r.data?.data
      if (d?.building) { setData(null); return }
      setData({ ...d, list: toRows(d.rows) })
    } catch (e) {
      if (id === reqId.current) toast.error(e?.response?.data?.detail || 'Could not load the sheet')
    } finally {
      if (id === reqId.current) setLoading(false)
    }
  }, [tab, view])

  useEffect(() => { loadStatus() }, [loadStatus])
  useEffect(() => { if (status?.run) loadTab() }, [status?.run?.session_id, status?.built_at, loadTab])   // eslint-disable-line react-hooks/exhaustive-deps
  // while a build runs: look again every 5 s
  useEffect(() => {
    if (status?.state?.status !== 'building') return undefined
    const t = setInterval(loadStatus, 5000)
    return () => clearInterval(t)
  }, [status?.state?.status, loadStatus])

  const rebuild = async () => {
    try {
      const r = await alcReportAPI.rebuild()
      toast.success(r.data?.message || 'Rebuild started')
      loadStatus()
    } catch (e) {
      toast.error(e?.response?.data?.detail || 'Rebuild not started')
    }
  }

  // Download: Excel = the summary sheets (up to 10,000 rows); CSV = any sheet, every row (user, 2026-11-19)
  const XLSX_MAX = 10000
  const download = async (kind, t) => {
    setDl({ busy: kind === 'xlsx' ? 'Excel' : t.label })
    try {
      const sid = status?.run?.session_id || 'run'
      if (kind === 'xlsx') saveBlob(await alcReportAPI.exportXlsx(), `ALC_REPORT_${sid}_SUMMARY.xlsx`)
      else saveBlob(await alcReportAPI.exportCsv(t.key), `ALC_REPORT_${sid}_${t.label}.csv`)
    } catch (e) {
      toast.error(e?.response?.status === 403 ? 'Download needs the Export permission on ALC Report' : 'Download failed')
    } finally { setDl(null) }
  }

  const spec = data?.spec
  const hovers = spec?.hovers || {}

  // the hover of a figure: its parts (non-zero), the total
  const showHover = (e, key, row) => {
    const r = e.currentTarget.getBoundingClientRect()
    setHov({ at: { x: r.left, y: r.bottom, top: r.top }, hover: hovers[key], row })
  }

  const columns = useMemo(() => {
    if (!spec) return []
    return spec.columns.map(c => {
      const figure = c.fmt !== 't' && c.fmt !== 'date'
      const col = { key: c.key, label: c.label, band: c.band, tip: c.tip, align: figure ? 'right' : undefined }
      if (c.fmt === 'p') col.value = (r) => (r[c.key] == null ? null : Math.round(num(r[c.key]) * 1000) / 10)
      const shown = (r) => {
        const v = r[c.key]
        if (c.fmt === 'p') return v == null ? '' : `${Math.round(num(v) * 100)}%`
        if (c.fmt === 'd') return <Fig v={v} dp={2} />
        if (figure) return <Fig v={v} />
        return fmt(v)
      }
      if (c.hover && hovers[c.hover]) {
        col.render = (r) => (isZero(r[c.key]) ? shown(r) : (
          <span className="border-b border-dotted border-gray-400 cursor-help" onMouseEnter={(e) => showHover(e, c.hover, r)}
            onMouseLeave={() => setHov(null)}>{shown(r)}</span>))
      } else if (c.drill) {
        col.render = (r) => {
          if (isZero(r[c.key])) return shown(r)
          const open = () => (c.drill.name === 'gap'
            ? go({ tab: r.TAB, gap_col: r.COL, gap_val: r.VAL, back: tab })
            : go({ tab: spec.key, drill: c.drill.name, ...argsOf(c.drill.args, r), back: tab }))
          return <button onClick={open} className="text-indigo-600 hover:underline font-medium" title="Open these rows">{shown(r)}</button>
        }
      } else if (c.link && LINK_DRILL[c.link]) {
        const L = LINK_DRILL[c.link]
        col.render = (r) => (r[c.key] == null || r[c.key] === '' ? '' : (
          <button onClick={() => go({ tab: spec.key, drill: c.link, ...argsOf(L.args, r), back: tab })}
            className="text-indigo-600 hover:underline" title={L.what(r)}>{fmt(r[c.key])}</button>))
      } else if (c.band === 'gaps' && c.fmt === 't') {
        col.render = (r) => {
          const v = r[c.key]
          if (v == null || v === '') return ''
          const cls = GAP_BAD.has(v) ? 'bg-rose-50 text-rose-700 border-rose-200'
            : GAP_NOTE.has(v) ? 'bg-amber-50 text-amber-800 border-amber-200' : 'text-gray-400 border-transparent'
          return <span className={`px-1 rounded border ${cls}`}>{v}</span>
        }
      } else if (c.fmt === 'p' || c.fmt === 'd') {
        col.render = shown
      }
      return col
    })
  }, [spec, hovers, go, tab])   // eslint-disable-line react-hooks/exhaustive-deps

  const bands = useMemo(() => (spec?.bands || []).map(b => ({ ...b, ...(BAND_CLS[b.color] || BAND_CLS.blue) })), [spec])
  const defaultHidden = useMemo(() => (spec?.columns || []).filter(c => c.hidden).map(c => c.key), [spec])

  // TOTAL row = the shown rows (the Excel's SUBTOTAL row); a % = sum ÷ sum
  const totals = useCallback((shownRows) => {
    const out = {}
    if (!spec) return out
    const sum = (k) => shownRows.reduce((a, r) => a + num(r[k]), 0)
    for (const c of spec.columns) {
      if (c.fmt === 'n' || c.fmt === 'd') {
        if (c.drill?.name === 'gap' || /^(SNO|ACS_D|ALC_D|SCH_DAYS|MRP|PAK_SZ|MJ_PER_OPT_MBQ)$/.test(c.key) || /_GR_DGR$/.test(c.key)) continue
        const s = sum(c.key)
        out[c.key] = c.fmt === 'd' ? dec(Math.round(s * 100) / 100) : s   // a figure: the TOTAL row follows Display › Numbers
      } else if (c.fmt === 'p' && c.ratio) {
        const d = sum(c.ratio[1])
        out[c.key] = d ? `${Math.round((sum(c.ratio[0]) / d) * 100)}%` : ''
      }
    }
    return out
  }, [spec])

  const rows = data?.list || []
  const filt = data?.filter || {}
  const filtered = !!(filt.gap_col || filt.drill)
  const tabs = status?.tabs || []
  const state = status?.state || {}
  const bk = status?.buckets || {}

  const filterWords = () => {
    if (filt.gap_col) return `${filt.gap_val}`
    if (filt.drill) {
      const who = filt.werks || filt.maj_cat || filt.comb || ''
      const words = { low_fr: 'LOW FR% MAJ_CATs', high_fr: 'HIGH FR% MAJ_CATs', old_short: 'OLD stores short > 50',
        upc_short: 'UPC stores short > 50', short100: 'stores short > 100', opt_short: 'stores with SHORT OPT', mj_stores: 'stores',
        st_mjs: 'MAJ_CATs', art_sizes: 'sizes', mj_opts: 'options', mj_sh1000: 'stores short > 1000' }
      return `${words[filt.drill] || filt.drill} of ${who}`
    }
    return ''
  }

  // the 01-ST-ONE-LINER counts on top of the sheet, as tiles (click: those stores)
  const tile = (label, value, key, f, tip) => (
    <Kpi key={key} label={label} value={value ?? '—'} tip={tip} active={!!tileFilter[key]}
      onClick={() => setTileFilter(tileFilter[key] ? {} : { [key]: f })} />
  )
  const tileFilters = Object.values(tileFilter)[0] || undefined

  return (
    <div className="p-4 space-y-3">
      <div className="flex flex-wrap items-center gap-3">
        <FileSpreadsheet className="text-indigo-600" size={22} />
        <div>
          <h1 className="text-lg font-bold text-gray-900">ALC Report</h1>
          <div className="text-xs text-gray-500">
            MR-ST-MJ-ALC-GAP-REPORT, live — run <b>{status?.run?.session_id || '…'}</b>
            {status?.run?.approved_at && <> approved {fmtDateTime(status.run.approved_at, { seconds: false })}</>}
            {status?.built_at && <> · read {fmtDateTime(status.built_at, { seconds: false })}{status.build_secs ? ` in ${Math.round(status.build_secs)} s` : ''}</>}
          </div>
        </div>
        <div className="flex-1" />
        <ScopeNote />
        <button onClick={() => setShowMissing(v => !v)} className="inline-flex items-center gap-1 px-2 py-1 text-xs border rounded hover:bg-gray-50">
          <Info size={13} /> Not in ARS yet ({status?.missing?.length || 0})
        </button>
        {canExport && status?.run && (
          <div className="relative">
            <button onClick={() => setDl(d => (d?.open ? null : { open: true }))} disabled={!!dl?.busy}
              className="inline-flex items-center gap-1 px-2 py-1 text-xs border rounded hover:bg-gray-50 disabled:opacity-60">
              {dl?.busy ? <Loader2 size={13} className="animate-spin" /> : <Download size={13} />} {dl?.busy ? `Making ${dl.busy}…` : 'Download ▾'}
            </button>
            {dl?.open && (
              <>
                <div onClick={() => setDl(null)} className="fixed inset-0 z-[65]" />
                <div role="menu" className="absolute right-0 top-full mt-1 z-[66] w-80 bg-white border border-gray-200 rounded-lg shadow-xl p-1 text-xs">
                  <button role="menuitem" onClick={() => download('xlsx')} className="flex items-start gap-2 w-full text-left px-2 py-1.5 rounded hover:bg-gray-50">
                    <FileSpreadsheet size={14} className="text-emerald-600 mt-0.5" />
                    <span><b>Excel — summary sheets (.xlsx)</b><br /><span className="text-gray-500">{tabs.filter(t => t.n <= XLSX_MAX).map(t => t.label).join(', ')} — groups, header colours, TOTAL row, filters; hover parts in collapsed columns</span></span>
                  </button>
                  <div className="px-2 pt-1.5 pb-0.5 text-[10px] text-gray-400 border-t mt-1">CSV — one sheet, every row (big sheets only as CSV)</div>
                  {tabs.map(t => (
                    <button key={t.key} role="menuitem" onClick={() => download('csv', t)} className="flex items-center gap-2 w-full text-left px-2 py-1 rounded hover:bg-gray-50">
                      <FileText size={13} className="text-gray-500" /> {t.label}
                      <span className="text-gray-400">{t.n.toLocaleString('en-IN')} rows{t.n > XLSX_MAX ? ' · CSV only' : ''}</span>
                    </button>
                  ))}
                </div>
              </>
            )}
          </div>
        )}
        {canRun && (
          <button onClick={rebuild} disabled={state.status === 'building'}
            title="Read the latest run again now (a few minutes)"
            className="inline-flex items-center gap-1 px-2 py-1 text-xs border rounded hover:bg-gray-50 disabled:opacity-50">
            <RefreshCw size={13} className={state.status === 'building' ? 'animate-spin' : ''} /> Rebuild
          </button>
        )}
      </div>

      {showMissing && (
        <div className="bg-white border rounded-lg p-3">
          <HoverTable title="Excel columns with no source in ARS (left out, or shown as said)" head={['Sheet', 'Column', 'How the page shows it']}
            rows={(status?.missing || []).map(m => [m.sheet, m.column, m.why])} />
        </div>
      )}

      {state.status === 'building' && (
        <div className="flex items-center gap-2 px-3 py-2 rounded border border-indigo-200 bg-indigo-50 text-sm text-indigo-800">
          <Loader2 size={15} className="animate-spin" />
          Reading run {state.session_id || ''} — {state.step || 'starting'} (started {fmtDateTime(state.started_at, { seconds: false })}).
          {status?.run ? ' The page shows the last read until it ends.' : ' The page fills when it ends (a few minutes).'}
        </div>
      )}
      {state.status === 'failed' && (
        <div className="px-3 py-2 rounded border border-rose-200 bg-rose-50 text-sm text-rose-700">The last read failed: {state.error}</div>
      )}

      {status?.run && (
        <div className="flex flex-wrap gap-1 border-b">
          {tabs.map(t => (
            <button key={t.key} onClick={() => go({ tab: t.key })}
              className={`px-3 py-1.5 text-xs font-semibold rounded-t border-b-2 -mb-px ${tab === t.key && !filtered ? 'border-indigo-600 text-indigo-700 bg-indigo-50' : 'border-transparent text-gray-600 hover:bg-gray-50'}`}>
              {t.label} <span className="font-normal text-gray-400">{t.n.toLocaleString('en-IN')}</span>
            </button>
          ))}
        </div>
      )}

      {data && tab === 'st' && !filtered && (
        <div className="flex flex-wrap gap-2">
          {tile('FR% < 80%', bk.fr_lt80, 'lt80', { FR_AFT: { max: 80, maxOp: '<' } }, 'Stores with FILL RATE% (AFT-ALC) below 80 %')}
          {tile('FR% > 120%', bk.fr_gt120, 'gt120', { FR_AFT: { min: 120, minOp: '>' } }, 'Stores with FILL RATE% (AFT-ALC) above 120 %')}
          {tile('FR% W/O EXCESS < 80%', bk.fwo_lt80, 'wlt80', { FR_WO_EXC: { max: 80, maxOp: '<' } })}
          {tile('FR% W/O EXCESS 80%–90%', bk.fwo_80_90, 'w8090', { FR_WO_EXC: { min: 80, minOp: '>', max: 90, maxOp: '<' } })}
        </div>
      )}

      {data && (spec?.scope === 'div' || filtered) && (
        <div className="flex flex-wrap items-center gap-2 text-xs">
          {filtered ? (
            <span className="inline-flex items-center gap-1 pl-2 pr-1 py-0.5 rounded-full bg-amber-50 border border-amber-200 text-amber-800">
              {spec?.label}: {filterWords()} · {rows.length.toLocaleString('en-IN')} rows, every division
              <button onClick={() => go({ tab: view.back || tab })} aria-label="Back to the whole sheet" className="hover:bg-amber-100 rounded-full p-0.5"><X size={11} /></button>
            </span>
          ) : (
            <label className="flex items-center gap-1 text-gray-600">Division
              <select value={data.div || ''} onChange={e => go({ tab, div: e.target.value })} className="border rounded px-1 py-0.5 text-xs">
                {Object.entries((data.divisions || []).reduce((a, d) => { (a[`${d.seg} · ${d.div}`] ||= []).push(d); return a }, {})).map(([g, ds]) => (
                  <optgroup key={g} label={g}>
                    {ds.map(d => <option key={d.key} value={d.key}>{d.div} · {d.sub} ({d.n.toLocaleString('en-IN')})</option>)}
                  </optgroup>
                ))}
              </select>
              <span className="text-gray-400">— 02-ST-MJ comes a sub-division at a time; a gap or a count opens its rows over every division</span>
            </label>
          )}
          {filtered && view.back && (
            <button onClick={() => go({ tab: view.back })} className="inline-flex items-center gap-1 text-indigo-600 hover:underline"><ArrowLeft size={12} /> Back</button>
          )}
        </div>
      )}

      {!status && <div className="text-sm text-gray-400 flex items-center gap-2"><Loader2 size={14} className="animate-spin" /> Loading…</div>}
      {status && !status.run && state.status !== 'building' && (
        <div className="text-sm text-gray-500">Not read yet. {canRun ? 'Press Rebuild to read the latest run.' : 'It is read after the next approved run.'}</div>
      )}

      {data && spec && (
        <div className="relative">
          {loading && <div className="absolute inset-0 z-30 bg-white/60 flex items-start justify-center pt-10"><Loader2 className="animate-spin text-indigo-600" /></div>}
          <GhTable key={`${spec.key}|${data.div || ''}|${filt.gap_col || ''}${filt.gap_val || ''}${filt.drill || ''}${filt.werks || ''}${filt.maj_cat || ''}${filt.comb || ''}|${Object.keys(tileFilter)[0] || ''}`}
            id={`alc.${spec.key}`} prefsPrefix={PREFS} exportPage={PAGE}
            rows={rows} columns={columns} bands={bands} rowKey={(r) => r._i}
            totals={spec.key === 'dashboard' ? undefined : totals}
            initialFilters={tileFilters}
            stickyFirst wrapHeader defaultHidden={defaultHidden} defaultSort={spec.sort}
            csvName={`ALC_REPORT_${spec.label}`} maxHeight="calc(100vh - 290px)"
            emptyText={filtered ? 'No rows with this' : 'No rows'} />
          <div className="text-[11px] text-gray-400 mt-1">
            {spec.title} · {spec.grain} · header colours as in the Excel · hover a dotted figure for its parts{canExport ? ' · Export ▾ downloads the table as CSV' : ''}
          </div>
        </div>
      )}

      {hov?.hover && (
        <FloatCard at={hov.at} width={320} className="p-2">
          <HoverTable title={hov.hover.title} head={hov.hover.head} align={['left', 'right']}
            rows={hov.hover.pack
              ? (hov.row[hov.hover.pack] || []).map(([i, v]) => [hov.hover.rows[i]?.[0] ?? `part ${i}`, fmtCell(v)])
              : hov.hover.rows.filter(([, k]) => !isZero(hov.row[k])).map(([l, k]) => [l, fmtCell(hov.row[k])])}
            foot={[[hov.hover.total[0], fmtCell(hov.row[hov.hover.total[1]])],
              ...(hov.hover.foot || []).map(([l, k]) => [l, fmtCell(hov.row[k])])]}
            note={hov.hover.note} />
        </FloatCard>
      )}
    </div>
  )
}

function fmtCell(v) {
  if (v == null || v === '') return '0'
  const n = num(v)
  return Number.isInteger(n) ? n.toLocaleString('en-IN') : n.toLocaleString('en-IN', { maximumFractionDigits: 2 })
}
