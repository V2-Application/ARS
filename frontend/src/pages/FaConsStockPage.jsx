/**
 * FA & CONS › Stock & MSA — SLOC-wise store stock / warehouse (MSA / DC) pool per ref or actual article,
 * from the latest calculation per stream. The grid is the shared GhTable (docs/obsidian/Table Standard.md,
 * same look as every FA & CONS table — user 2026-11-20 "same type of table format everywhere"): search,
 * cascading column filters, sort, Columns (the SLOC columns are one group, hidden at first), Display,
 * TOTAL row, Export. STK_TTL and #Art open their breakdown as a table-style hover card.
 */
import { useEffect, useMemo, useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import { Play, RefreshCw, Store, Boxes, PackageOpen, Warehouse, Layers } from 'lucide-react'
import toast from 'react-hot-toast'
import { faConsAPI } from '@/services/api'
import useAuthStore from '@/store/authStore'
import { FcHeader, Segmented, LoadError, errText } from '@/components/facons/FcUi'
import { fmtDateTime } from '@/utils/istTime'
import { GhTable, Kpi, Fig } from '@/components/reports/GhTable'
import { FloatCard, HoverTable } from '@/components/reports/HoverTable'
import { fmtDay, ageDays, ageTone } from '@/components/facons/stockAge'
import StockAgeNotice, { useStockFreshness } from '@/components/facons/StockAgeNotice'

const PAGE = 'PAGE_FA_STOCK'
const PREFS = 'faConsStock.table.'
const STREAMS = [{ key: 'ALL', label: 'All', icon: Layers }, { key: 'FA', label: 'FA', icon: Store }, { key: 'CONS', label: 'CONS', icon: Boxes }]
const SCOPES = [{ key: 'STORE', label: 'Store stock', icon: PackageOpen }, { key: 'MSA', label: 'MSA / DC pool', icon: Warehouse }]
const GRAINS = [{ key: 'ref', label: 'Ref article', icon: Layers }, { key: 'article', label: 'Actual article', icon: Boxes }]

// a figure that opens its breakdown as a table on hover (Table Standard 7.3); 0 = plain, no hover
function HoverFig({ v, title, head, rows, foot }) {
  const [at, setAt] = useState(null)
  if (!v || !rows?.length) return <Fig v={v || 0} />
  return (
    <span className="cursor-help underline decoration-dotted underline-offset-2"
      onMouseEnter={e => { const b = e.currentTarget.getBoundingClientRect(); setAt({ x: b.left, y: b.bottom, top: b.top }) }}
      onMouseLeave={() => setAt(null)}>
      <Fig v={v} />
      {at && <FloatCard at={at} width={260}><HoverTable title={title} head={head} rows={rows} foot={foot} align={['left', 'right']} /></FloatCard>}
    </span>
  )
}

export default function FaConsStockPage() {
  const can = useAuthStore(s => s.can)
  const canRun = can(PAGE, 'RUN')
  const canExport = can(PAGE, 'EXPORT')
  // ?stream=CONS — the header bell's stock notice opens the page on its stream
  const [params] = useSearchParams()
  const first = ['ALL', 'FA', 'CONS'].includes(String(params.get('stream') || '').toUpperCase()) ? String(params.get('stream')).toUpperCase() : 'FA'
  const [stream, setStream] = useState(first)
  const [scope, setScope] = useState('STORE')
  const [grain, setGrain] = useState('ref')
  // stock date: starts on the latest date in the data; an earlier date reads the Get Data archive (user 2026-11-30)
  const [date, setDate] = useState('')
  const [dates, setDates] = useState(null)      // { latest, store_latest, msa_latest, archive_from, archive_to }
  const [fresh, reloadFresh] = useStockFreshness()
  const [running, setRunning] = useState(false)
  const [loading, setLoading] = useState(false)
  const [results, setResults] = useState(null)
  const [syncing, setSyncing] = useState(false)
  const [err, setErr] = useState({})            // background reads that failed: { results, dates, sloc } → said on the page

  const load = async (s = stream, sc = scope, g = grain) => {
    setLoading(true)
    try { const { data } = await faConsAPI.stockResults(s, sc, undefined, g); setResults(data.data); setErr(x => ({ ...x, results: undefined })) }
    catch (e) { setErr(x => ({ ...x, results: errText(e) || '' })); toast.error(errText(e) || 'Failed to load results') } finally { setLoading(false) }
  }
  useEffect(() => { load(stream, scope, grain) }, [stream, scope, grain])   // eslint-disable-line react-hooks/exhaustive-deps

  // new SLOCs in the live stock are found on page open (activate them on SLOC Settings) — once per open, not on
  // every stream click; the server looks at most every 10 minutes (2026-11-30 speed review)
  useEffect(() => {
    let alive = true
    ;(async () => {
      setSyncing(true)
      try {
        const r = await faConsAPI.syncSloc('FA')
        const added = Number(r?.data?.data?.added ?? 0)
        if (alive && added > 0) toast(`${added} new SLOC${added > 1 ? 's' : ''} found — review on SLOC Settings`, { icon: '🔄' })
        if (alive) setErr(x => ({ ...x, sloc: undefined }))
      } catch (e) { if (alive) setErr(x => ({ ...x, sloc: errText(e) || '' })) } finally { if (alive) setSyncing(false) }
    })()
    return () => { alive = false }
  }, [])

  const loadDates = () => faConsAPI.stockDates().then(({ data }) => {
    const d = data.data || {}
    setDates(d); setDate(cur => cur || d.latest || ''); setErr(x => ({ ...x, dates: undefined }))
  }).catch(e => { setDates(null); setErr(x => ({ ...x, dates: errText(e) || '' })) })
  useEffect(() => { loadDates() }, [])

  const latest = dates?.latest || ''
  const backDate = !!(date && latest && date < latest)

  // one Calculate for FA and CONS together, DIV FA + CO (user 2026-11-30: "both at a time, not separate").
  // The latest date is sent as no date (each source its own newest); an earlier date reads the archive.
  // the stock age notice's button (it passes its stream) always calculates the latest date
  const onCalc = async (fromNotice) => {
    const day = typeof fromNotice === 'string' || !backDate ? undefined : date
    if (day && latest && day > latest) { toast.error(`No stock after ${fmtDay(latest)} — the newest date in the data`); return }
    setRunning(true)
    try {
      const { data } = await faConsAPI.stockCalc('ALL', day, ['FA', 'CO'])
      toast.success(data.message || 'Calculated', { duration: 6000 })
      ;(data.data?.warnings || []).forEach(w => toast(w, { icon: '⚠️' }))
      load(); reloadFresh(true); window.dispatchEvent(new Event('ars:bell'))
    } catch (e) { toast.error(e.response?.data?.detail || 'Calculation failed', { duration: 9000 }) } finally { setRunning(false) }
  }

  const slocs = results?.columns || []
  const columns = useMemo(() => {
    const st = stream === 'ALL' ? [{ key: 'stream', label: 'STREAM' }] : []
    const loc = scope === 'MSA'
      ? [{ key: 'loc', label: 'RDC', cls: 'font-mono' }, { key: 'seg', label: 'SEG' }, { key: 'div', label: 'DIV' }, { key: 'sub_div', label: 'SUB_DIV' }]
      : [{ key: 'loc', label: 'STORE', cls: 'font-mono' }, { key: 'site_name', label: 'STORE NAME' }, { key: 'rdc', label: 'RDC' }, { key: 'hub', label: 'HUB' },
        { key: 'st_status', label: 'STATUS' }, { key: 'op_dt', label: 'OP DATE', value: r => r.op_dt, render: r => fmtDay(r.op_dt) }]
    const prod = grain === 'article'
      ? [{ key: 'maj_cat', label: 'MAJ_CAT' }, { key: 'ref_art', label: 'REF ARTICLE', cls: 'font-mono' }, { key: 'article_number', label: 'ARTICLE', cls: 'font-mono' },
        { key: 'ref_art_desc', label: 'DESCRIPTION' }, { key: 'clr', label: 'CLR' }, { key: 'sz', label: 'SZ' }]
      : [{ key: 'maj_cat', label: 'MAJ_CAT' }, { key: 'ref_art', label: 'REF ARTICLE', cls: 'font-mono' }, { key: 'ref_art_desc', label: 'DESCRIPTION' },
        { key: 'articles', label: '#ART', align: 'right', tip: 'Actual articles clubbed under the ref — hover for each one’s stock',
          render: r => <HoverFig v={r.articles} title={`${r.loc} / ${r.ref_art} · actual articles`} head={['Article', 'Stock']}
            rows={(r.arts || []).map(a => [a.article_number, <Fig key={a.article_number} v={a.qty} />])} /> }]
    const sl = slocs.map(s => ({ key: `sloc:${s}`, label: s, align: 'right', band: 'sloc', value: r => r.slocs?.[s] ?? 0 }))
    const ttl = { key: 'stk_ttl', label: 'STK_TTL', align: 'right', tip: 'Total of the active SLOCs — hover for the SLOC-wise breakup',
      render: r => <b><HoverFig v={r.stk_ttl} title={`${r.loc} / ${r.ref_art} · SLOC-wise`} head={['SLOC', 'Qty']}
        rows={Object.entries(r.slocs || {}).map(([k, q]) => [k, <Fig key={k} v={q} />])} foot={['STK_TTL', <Fig key="t" v={r.stk_ttl} />]} /></b> }
    return [...st, ...loc, ...prod, ttl, ...sl]          // STK_TTL first, then its SLOC split (user 2026-11-27)
  }, [slocs.join('|'), scope, grain, stream])   // eslint-disable-line react-hooks/exhaustive-deps
  const bands = [{ key: 'sloc', label: 'SLOC-wise stock', tip: 'One column per active SLOC — show / hide them in Columns' }]
  const totals = shown => {
    const t = { [columns[0]?.key || 'loc']: 'TOTAL', stk_ttl: shown.reduce((n, r) => n + (+r.stk_ttl || 0), 0) }
    slocs.forEach(s => { t[`sloc:${s}`] = shown.reduce((n, r) => n + (+r.slocs?.[s] || 0), 0) })
    return t
  }
  const age = ageDays(results?.calc_date)

  return (
    <div className="p-4 space-y-3">
      <FcHeader title="Stock & MSA" right={<>
        <Segmented options={STREAMS} value={stream} onChange={setStream} />
        <Segmented options={SCOPES} value={scope} onChange={setScope} tone="dark" />
        <Segmented options={GRAINS} value={grain} onChange={setGrain} tone="indigo" />
      </>}>
        SLOC-wise stock of the latest calculation — one column per active SLOC (in Columns) and STK_TTL. Calculate runs FA (DIV FA) and CONS (DIV CO) together.
      </FcHeader>

      <div className="flex flex-wrap items-center gap-2">
        <label className="text-[11px] text-gray-500 flex items-center gap-1.5"
          title={`Starts on the latest stock date in the data${latest ? ` (${fmtDay(latest)})` : ''}. An earlier date is read from the Get Data archive (ET_STORE_STOCK__ARCH / ET_MSA_STK__ARCH)${dates?.archive_from ? `, which holds ${fmtDay(dates.archive_from)} – ${fmtDay(dates.archive_to)}` : ''}.`}>Stock date
          <input type="date" value={date} min={dates?.archive_from || undefined} max={latest || undefined}
            onChange={e => setDate(e.target.value || latest)} className="input !w-40 !py-0.5" /></label>
        {latest && (backDate
          ? <span className="text-[11px] px-1.5 py-0.5 rounded bg-amber-100 text-amber-800 font-semibold"
              title="A back date: Calculate reads ET_STORE_STOCK__ARCH and ET_MSA_STK__ARCH for this day">Back date · from the archive</span>
          : <span className="text-[11px] text-gray-500">latest in the data</span>)}
        {date !== latest && latest && <button onClick={() => setDate(latest)} className="text-[11px] text-primary-700 hover:underline">back to latest</button>}
        <button onClick={onCalc} disabled={running || !canRun} className="btn-primary btn-sm flex items-center gap-1.5"
          title={canRun ? 'Calculates FA (DIV FA) and CONS (DIV CO) together' : "Needs 'Calculate' on Stock & MSA (Settings › Roles)"}>
          <Play size={14} className={running ? 'animate-pulse' : ''} /> {running ? 'Calculating FA + CONS…' : 'Calculate FA + CONS'}</button>
        {dates?.archive_from && <span className="text-[10px] text-gray-400">archive {fmtDay(dates.archive_from)} – {fmtDay(dates.archive_to)}</span>}
        <button onClick={() => load()} className="btn-secondary btn-sm flex items-center gap-1.5"><RefreshCw size={14} className={loading ? 'animate-spin' : ''} /> Refresh</button>
        {syncing && <span className="text-[10px] text-gray-400 flex items-center gap-1"><RefreshCw size={11} className="animate-spin" /> Checking SLOCs…</span>}
      </div>
      {err.results !== undefined && <LoadError what="The stock rows" why={err.results} onRetry={() => load()} />}
      {err.dates !== undefined && <LoadError what="The stock dates (newest day, archive)" why={err.dates} onRetry={loadDates} />}
      {err.sloc !== undefined && <LoadError what="The check for new SLOCs" why={err.sloc} />}

      {/* stock older than day-1: say so, and whether a Calculate would change anything (user 2026-11-27) */}
      <StockAgeNotice streams={stream === 'ALL' ? ['FA', 'CONS'] : [stream]} fresh={fresh} onCalc={onCalc} canRun={canRun} busy={running} />

      {results && (
        <div className="flex flex-wrap gap-2">
          <Kpi label={`${stream} · rows`} value={<Fig v={results.row_count} />} />
          <Kpi label={`STK_TTL · ${scope === 'MSA' ? 'warehouse pool' : 'store stock'}`} value={<Fig v={results.total_qty} />} tone="text-primary-700" />
          <Kpi label="Stock date" value={fmtDay(results.calc_date)} tone={ageTone(age)}
            sub={[age != null && `${age} day${age === 1 ? '' : 's'} old`, results.calculated_at && `calculated ${fmtDateTime(results.calculated_at, { seconds: false })}`].filter(Boolean).join(' · ')} />
        </div>
      )}

      {/* mounted once the rows (and so the SLOC columns) are in: the SLOC group starts hidden (defaultHidden is read at mount) */}
      {!results ? <div className="card p-6 text-center text-sm text-gray-400">{loading ? 'Loading…' : 'No data'}</div> : (
      <GhTable key={`${scope}|${grain}|${slocs.join('|')}`} id={`grid_${scope}_${grain}`} prefsPrefix={PREFS} exportPage={PAGE} rows={results?.items || []} columns={columns} bands={bands}
        defaultHidden={slocs.map(s => `sloc:${s}`)} rowKey={(r, i) => `${r.stream}|${r.loc}|${r.ref_art}|${r.article_number || ''}|${r.sz || ''}|${i}`}
        csvName={`facons_stock_${stream}_${scope}_${grain}`} stickyFirst compact totals={totals} defaultSort={{ key: 'stk_ttl', dir: 'desc' }}
        emptyText={loading ? 'Loading…' : 'No stock rows — switch SLOCs on in SLOC Settings, then Calculate'} />)}
      {!canExport && <div className="text-[10px] text-gray-400">CSV download needs “Export CSV” on Stock &amp; MSA.</div>}
    </div>
  )
}
