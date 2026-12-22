/**
 * Article picture from the article master site (https://articlemaster.v2retail.net) — user, 2026-11-26:
 * "open image. in case of image available in this address than open, in case of not match than validate
 * gen_art and show me complete image related that gen_art".
 *
 * <ArticleImageButton ga clr /> — a small picture icon beside a GEN_ART. Click → the picture window:
 *   · the option's own picture (GEN_ART-COLOUR.jpg, colour under its new and old SAP codes), or
 *   · no picture for the colour → the GEN_ART is checked in the ARS article master and every picture
 *     of the GEN_ART is shown (every colour + the generic picture), or
 *   · nothing on the site / GEN_ART not in the master → says so.
 * Full screen is the default (user, 2026-11-27 "open image full screen", "default full screen"): the icon opens the
 * picture on the whole screen (browser full screen when the browser allows, else the whole window); click / Z zooms
 * in on that spot, drag moves, ← → next picture, Esc closes. ⤡ (or F) → the small window with the details; ⤢ back.
 * No picture at all → the small window with the message.
 * Backend: GET /article-images (backend/app/services/article_images.py has the file-name rules).
 */
import { useEffect, useLayoutEffect, useRef, useState, useCallback } from 'react'
import { createPortal } from 'react-dom'
import { Image as ImageIcon, X, RefreshCw, ExternalLink, CheckCircle2, AlertTriangle, Loader2, ChevronLeft, ChevronRight,
         Maximize2, Minimize2, ZoomIn, ZoomOut } from 'lucide-react'
import { articleImageAPI } from '../../services/api'

const label = (i) => (i.kind === 'GENERIC' ? 'Generic' : i.code && i.code !== i.clr ? `${i.clr} (${i.code})` : i.clr)
const noMod = (e) => !e.ctrlKey && !e.metaKey && !e.altKey

// The picture on the whole screen. Click the picture (or Z) to zoom in on that spot, drag to move, click again for
// the whole picture; a click on the black around the whole picture closes, like Esc.
function FullView({ imgs, sel, setSel, ga, broken, setBroken, optFiles, note, loading, onRefresh, onWindow, onClose }) {
  const cur = imgs[sel]
  const boxRef = useRef(null)
  const imgRef = useRef(null)
  const drag = useRef(null)
  const wasDrag = useRef(false)
  const [zoom, setZoom] = useState(null)   // null = whole picture; { w, fx, fy } = zoomed width + the spot to centre
  useEffect(() => { setZoom(null) }, [sel])

  const zoomAt = (fx, fy) => {
    const im = imgRef.current
    if (!im) return
    const r = im.getBoundingClientRect()
    setZoom({ w: Math.max(im.naturalWidth || 0, r.width * 2.5), fx, fy })
  }
  const toggleZoom = () => (zoom ? setZoom(null) : zoomAt(0.5, 0.5))

  useLayoutEffect(() => {
    const b = boxRef.current, im = imgRef.current
    if (!zoom || !b || !im) return
    b.scrollLeft = im.offsetLeft + zoom.fx * im.offsetWidth - b.clientWidth / 2
    b.scrollTop = im.offsetTop + zoom.fy * im.offsetHeight - b.clientHeight / 2
  }, [zoom])

  useEffect(() => {
    const k = (e) => { if ((e.key === 'z' || e.key === 'Z') && noMod(e)) { e.preventDefault(); toggleZoom() } }
    window.addEventListener('keydown', k, true)
    return () => window.removeEventListener('keydown', k, true)
  })

  const onDown = (e) => {
    if (!zoom || e.button !== 0) return
    const b = boxRef.current
    drag.current = { x: e.clientX, y: e.clientY, l: b.scrollLeft, t: b.scrollTop, moved: false }
  }
  const onMove = (e) => {
    const d = drag.current
    if (!d) return
    const dx = e.clientX - d.x, dy = e.clientY - d.y
    if (Math.abs(dx) + Math.abs(dy) > 4) d.moved = true
    boxRef.current.scrollLeft = d.l - dx
    boxRef.current.scrollTop = d.t - dy
  }
  const onUp = () => { if (drag.current) wasDrag.current = drag.current.moved; drag.current = null }
  const onImgClick = (e) => {
    e.stopPropagation()
    if (wasDrag.current) { wasDrag.current = false; return }
    if (zoom) { setZoom(null); return }
    const r = e.currentTarget.getBoundingClientRect()
    zoomAt((e.clientX - r.left) / r.width, (e.clientY - r.top) / r.height)
  }
  const step = (n) => setSel(s => (s + n + imgs.length) % imgs.length)
  const btn = 'p-1.5 rounded hover:bg-white/15 text-gray-200 hover:text-white'

  return createPortal(
    <div className="fixed inset-0 z-[130] bg-black flex flex-col select-none" onClick={e => e.stopPropagation()}>
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1 px-4 py-1.5 text-xs text-gray-300 bg-neutral-900">
        <span className="font-semibold text-white text-sm">{ga}</span>
        <span className={optFiles.has(cur.file) ? 'font-medium text-emerald-300' : 'text-gray-200'}>{label(cur)}</span>
        <span className="text-gray-500">{cur.file}</span>
        {imgs.length > 1 && <span className="text-gray-400">{sel + 1} / {imgs.length}</span>}
        {note}
        <div className="flex-1" />
        <span className="hidden lg:inline text-gray-500">{zoom ? 'Drag to move · click for the whole picture' : 'Click the picture to zoom in'}</span>
        <button className={btn} onClick={toggleZoom} title={zoom ? 'Whole picture (Z)' : 'Zoom in (Z)'}>
          {zoom ? <ZoomOut size={17} /> : <ZoomIn size={17} />}
        </button>
        <button className={btn} onClick={onRefresh} disabled={loading} title="Check the article master site again (pictures added since)">
          <RefreshCw size={16} className={loading ? 'animate-spin' : ''} />
        </button>
        <a className={btn} href={cur.url} target="_blank" rel="noreferrer" title="Open the picture in a new tab"><ExternalLink size={17} /></a>
        <button className={btn} onClick={onWindow} title="Small window with the details (F)"><Minimize2 size={17} /></button>
        <button className={btn} onClick={onClose} title="Close (Esc)"><X size={18} /></button>
      </div>

      <div className="relative flex-1 min-h-0">
        <div ref={boxRef} className={`absolute inset-0 ${zoom ? 'overflow-auto' : 'overflow-hidden'}`}
             onMouseDown={onDown} onMouseMove={onMove} onMouseUp={onUp} onMouseLeave={onUp}
             onClick={() => { if (!zoom) onClose() }}>
          <div className={zoom ? 'flex w-max h-max min-w-full min-h-full' : 'flex w-full h-full p-2'}>
            {broken[cur.file]
              ? <span className="m-auto text-sm text-rose-300">The picture did not load in the browser ({cur.file}).</span>
              : <img ref={imgRef} src={cur.url} alt={`${ga} ${label(cur)}`} draggable={false} onClick={onImgClick}
                     onError={() => setBroken(b => ({ ...b, [cur.file]: true }))}
                     className={`m-auto ${zoom ? 'cursor-grab active:cursor-grabbing' : 'max-w-full max-h-full object-contain cursor-zoom-in'}`}
                     style={zoom ? { width: zoom.w, maxWidth: 'none', maxHeight: 'none' } : undefined} />}
          </div>
        </div>
        {imgs.length > 1 && (
          <>
            <button className="absolute left-3 top-1/2 -translate-y-1/2 p-2 rounded-full bg-white/10 hover:bg-white/25 text-white" title="Previous (←)"
                    onClick={() => step(-1)}><ChevronLeft size={26} /></button>
            <button className="absolute right-3 top-1/2 -translate-y-1/2 p-2 rounded-full bg-white/10 hover:bg-white/25 text-white" title="Next (→)"
                    onClick={() => step(1)}><ChevronRight size={26} /></button>
          </>
        )}
      </div>

      {imgs.length > 1 && (
        <div className="overflow-x-auto px-4 py-2 bg-neutral-900">
          <div className="flex gap-2 w-max mx-auto">
            {imgs.map((i, n) => (
              <button key={i.file} onClick={() => setSel(n)} title={`${label(i)} · ${i.file}`}
                      className={`shrink-0 w-20 rounded overflow-hidden border text-[10px] ${n === sel ? 'border-white ring-2 ring-white/40 text-white' : 'border-white/20 hover:border-white/60 opacity-70 hover:opacity-100 text-gray-300'}`}>
                <div className="h-12 flex items-center justify-center bg-black">
                  {broken[i.file] ? <span className="text-rose-300">not loaded</span>
                    : <img src={i.url} alt="" loading="lazy" className="max-h-12 max-w-full object-contain" />}
                </div>
                <div className={`px-1 py-0.5 truncate ${optFiles.has(i.file) ? 'text-emerald-300 font-semibold' : ''}`}>{label(i)}</div>
              </button>
            ))}
          </div>
        </div>
      )}
    </div>,
    document.body,
  )
}

export function ArticleImageWindow({ ga, clr, onClose, startFull = true }) {
  const [state, setState] = useState({ loading: true, data: null, err: null })
  const [sel, setSel] = useState(0)
  const [broken, setBroken] = useState({})

  const load = useCallback((fresh = false) => {
    setState(s => ({ ...s, loading: true, err: null }))
    articleImageAPI.get({ gen_art: ga, clr: clr || undefined, ...(fresh ? { fresh: 1 } : {}) })
      .then(r => { setState({ loading: false, data: r.data?.data || r.data, err: null }); setSel(0); setBroken({}) })
      .catch(e => setState({ loading: false, data: null, err: e?.response?.data?.detail || e?.message || 'Could not load the pictures' }))
  }, [ga, clr])
  useEffect(() => { load() }, [load])

  const d = state.data
  // the option's own pictures first; when there are none, every picture of the GEN_ART
  const imgs = d ? (d.match === 'OPTION' ? [...d.option, ...d.images.filter(i => !d.option.some(o => o.file === i.file))] : d.images) : []
  const nOpt = d?.option?.length || 0
  const selN = Math.min(sel, Math.max(imgs.length - 1, 0))
  const cur = imgs[selN]
  const optFiles = new Set(d?.match === 'OPTION' ? d.option.map(o => o.file) : [])

  // Full screen (the default): the view fills the window and the browser's own full screen is asked for too, while the
  // click that opened it still counts (browsers allow full screen only right after a click). Esc closes either way.
  const [full, setFull] = useState(startFull)
  const ownFs = useRef(false)
  const askedFs = useRef(false)
  const closeRef = useRef(onClose)
  closeRef.current = onClose
  const askBrowserFs = useCallback(() => {
    askedFs.current = true
    const el = document.documentElement
    if (document.fullscreenElement || !el.requestFullscreen || navigator.userActivation?.isActive === false) return
    el.requestFullscreen().then(() => { ownFs.current = true }).catch(() => { /* not allowed: the view still fills the window */ })
  }, [])
  const openFull = useCallback(() => { setFull(true); askBrowserFs() }, [askBrowserFs])
  const closeFull = useCallback(() => {
    setFull(false)
    const mine = ownFs.current
    ownFs.current = false
    if (mine && document.fullscreenElement) document.exitFullscreen?.().catch(() => {})
  }, [])
  useEffect(() => {
    // the browser ended its full screen (its own Esc) → close, as Esc does here
    const ch = () => { if (!document.fullscreenElement && ownFs.current) { ownFs.current = false; closeRef.current() } }
    document.addEventListener('fullscreenchange', ch)
    return () => {
      document.removeEventListener('fullscreenchange', ch)
      if (ownFs.current && document.fullscreenElement) document.exitFullscreen?.().catch(() => {})
    }
  }, [])
  useEffect(() => {
    if (full && !state.loading && cur && !askedFs.current) askBrowserFs()
  }, [full, state.loading, cur, askBrowserFs])

  useEffect(() => {
    const k = (e) => {
      if (e.key === 'Escape') { e.stopPropagation(); onClose() }
      if ((e.key === 'f' || e.key === 'F') && noMod(e) && cur && !broken[cur.file]) { e.preventDefault(); if (full) closeFull(); else openFull() }
      if (e.key === 'ArrowRight' && imgs.length > 1) setSel(s => (s + 1) % imgs.length)
      if (e.key === 'ArrowLeft' && imgs.length > 1) setSel(s => (s - 1 + imgs.length) % imgs.length)
    }
    window.addEventListener('keydown', k, true)
    return () => window.removeEventListener('keydown', k, true)
  }, [onClose, imgs.length, full, openFull, closeFull, cur, broken])

  let note = null
  if (d) {
    if (d.match === 'OPTION') {
      note = <span className="inline-flex items-center gap-1 text-emerald-700"><CheckCircle2 size={13} /> Picture of colour {d.clr}{nOpt > 1 ? ` · ${nOpt} pictures` : ''}</span>
    } else if (d.match === 'GEN_ART') {
      note = (
        <span className="inline-flex flex-wrap items-center gap-1 text-amber-700">
          <AlertTriangle size={13} /> No picture for colour {d.clr || '—'} on the article master site.
          <span className="text-gray-700">GEN_ART {d.valid ? 'checked in the article master ✓' : 'NOT in the ARS article master'} — showing every picture of GEN_ART {d.gen_art} ({imgs.length}).</span>
        </span>
      )
    } else if (d.valid) {
      note = <span className="inline-flex items-center gap-1 text-rose-700"><AlertTriangle size={13} /> GEN_ART {d.gen_art} is in the article master, but the article master site has no picture for it (any colour).</span>
    } else {
      note = <span className="inline-flex items-center gap-1 text-rose-700"><AlertTriangle size={13} /> GEN_ART {d.gen_art} is not in the ARS article master and the site has no picture for it — check the number.</span>
    }
  }
  // the same message on the full-screen bar (only OPTION / GEN_ART have pictures to show there)
  const fullNote = d?.match === 'OPTION'
    ? <span className="inline-flex items-center gap-1 text-emerald-300"><CheckCircle2 size={13} /> Picture of colour {d.clr}</span>
    : d?.match === 'GEN_ART'
      ? <span className="inline-flex items-center gap-1 text-amber-300"><AlertTriangle size={13} /> No picture for colour {d.clr || '—'} — every picture of GEN_ART {d.gen_art}
          {d.valid ? ' (checked in the article master ✓)' : ' (NOT in the ARS article master)'}</span>
      : null

  return createPortal(
    <div className="fixed inset-0 z-[120] bg-black/50 flex items-center justify-center p-3" onClick={(e) => { e.stopPropagation(); onClose() }}>
      <div className="bg-white rounded-lg shadow-2xl w-full max-w-5xl max-h-[94vh] flex flex-col" onClick={e => e.stopPropagation()}>
        <div className="flex flex-wrap items-center gap-2 px-4 py-2.5 border-b border-gray-100 text-xs">
          <ImageIcon size={15} className="text-indigo-600" />
          <span className="font-semibold text-gray-800 text-sm">{ga}{clr ? ` · ${clr}` : ''}</span>
          {d?.maj_cat && <span className="text-gray-500">{d.maj_cat}</span>}
          {d?.desc && <span className="text-gray-500 truncate max-w-[360px]" title={d.desc}>{d.desc}</span>}
          <div className="flex-1" />
          {!state.loading && cur && !broken[cur.file] && (
            <button onClick={openFull} title="Full screen (F)" className="p-1 border border-gray-300 rounded hover:bg-gray-50 text-gray-600">
              <Maximize2 size={13} />
            </button>
          )}
          <button onClick={() => load(true)} disabled={state.loading} title="Check the article master site again (pictures added since)"
                  className="p-1 border border-gray-300 rounded hover:bg-gray-50 text-gray-600 disabled:opacity-50">
            <RefreshCw size={13} className={state.loading ? 'animate-spin' : ''} />
          </button>
          <button onClick={onClose} title="Close (Esc)"><X size={16} className="text-gray-400 hover:text-gray-600" /></button>
        </div>

        <div className="px-4 py-2 text-xs border-b border-gray-100 min-h-[32px] flex items-center">
          {state.loading && <span className="inline-flex items-center gap-1 text-gray-500"><Loader2 size={13} className="animate-spin" /> Looking for the picture…</span>}
          {!state.loading && state.err && <span className="text-rose-700">{String(state.err)}</span>}
          {!state.loading && note}
        </div>

        {!state.loading && cur && (
          <div className="flex-1 min-h-0 flex flex-col">
            <div className="relative flex-1 min-h-0 flex items-center justify-center bg-gray-50 px-10 py-3">
              {imgs.length > 1 && (
                <button className="absolute left-2 p-1.5 rounded-full bg-white/90 border border-gray-200 hover:bg-white" title="Previous (←)"
                        onClick={() => setSel(s => (s - 1 + imgs.length) % imgs.length)}><ChevronLeft size={18} /></button>
              )}
              {broken[cur.file]
                ? <span className="text-xs text-rose-700">The picture did not load in the browser ({cur.file}).</span>
                : <img src={cur.url} alt={`${ga} ${label(cur)}`} onClick={openFull} title="Full screen (F)"
                       className="max-h-[62vh] max-w-full object-contain rounded shadow-sm bg-white cursor-zoom-in"
                       onError={() => setBroken(b => ({ ...b, [cur.file]: true }))} />}
              {imgs.length > 1 && (
                <button className="absolute right-2 p-1.5 rounded-full bg-white/90 border border-gray-200 hover:bg-white" title="Next (→)"
                        onClick={() => setSel(s => (s + 1) % imgs.length)}><ChevronRight size={18} /></button>
              )}
            </div>
            <div className="flex items-center gap-2 px-4 py-1.5 text-xs text-gray-600 border-t border-gray-100">
              <span className="font-medium text-gray-800">{label(cur)}</span>
              <span className="text-gray-400">{cur.file}</span>
              <div className="flex-1" />
              {!broken[cur.file] && (
                <button onClick={openFull} className="inline-flex items-center gap-1 text-indigo-700 hover:underline">
                  Full screen <Maximize2 size={12} />
                </button>
              )}
              <a href={cur.url} target="_blank" rel="noreferrer" className="inline-flex items-center gap-1 text-indigo-700 hover:underline">
                Open picture <ExternalLink size={12} />
              </a>
            </div>
            {imgs.length > 1 && (
              <div className="flex gap-2 overflow-x-auto px-4 py-2 border-t border-gray-100">
                {imgs.map((i, n) => (
                  <button key={i.file} onClick={() => setSel(n)} title={`${label(i)} · ${i.file}`}
                          className={`shrink-0 w-24 rounded border text-[10px] text-gray-600 bg-white overflow-hidden ${n === sel ? 'border-indigo-500 ring-2 ring-indigo-200' : 'border-gray-200 hover:border-gray-400'}`}>
                    <div className="h-20 flex items-center justify-center bg-gray-50">
                      {broken[i.file] ? <span className="text-rose-600">not loaded</span>
                        : <img src={i.url} alt="" loading="lazy" className="max-h-20 max-w-full object-contain" onError={() => setBroken(b => ({ ...b, [i.file]: true }))} />}
                    </div>
                    <div className={`px-1 py-0.5 truncate ${d?.match === 'OPTION' && n < nOpt ? 'font-semibold text-emerald-700' : ''}`}>{label(i)}</div>
                  </button>
                ))}
              </div>
            )}
          </div>
        )}

        {!state.loading && d && (
          <details className="px-4 py-2 text-[11px] text-gray-500 border-t border-gray-100">
            <summary className="cursor-pointer select-none">How the picture is found · colours of the GEN_ART</summary>
            <table className="mt-1.5 text-[11px] border border-gray-200">
              <thead className="bg-gray-50 text-gray-600">
                <tr><th className="px-2 py-1 text-left">COLOUR (ARS CLR)</th><th className="px-2 py-1 text-left">CODES TRIED (new, then old SAP codes)</th><th className="px-2 py-1 text-right">PICTURES</th></tr>
              </thead>
              <tbody>
                {(d.colours || []).map(c => (
                  <tr key={c.clr} className={`border-t border-gray-100 ${c.clr === d.clr ? 'bg-indigo-50/50' : ''}`}>
                    <td className="px-2 py-0.5 font-medium text-gray-700">{c.clr}{c.in_master ? '' : ' (not in master)'}</td>
                    <td className="px-2 py-0.5">{c.codes.join(', ')}</td>
                    <td className="px-2 py-0.5 text-right">{c.found}</td>
                  </tr>
                ))}
                <tr className="border-t border-gray-100"><td className="px-2 py-0.5 font-medium text-gray-700">Generic</td><td className="px-2 py-0.5">{d.gen_art}.jpg / .jpeg / .png</td>
                  <td className="px-2 py-0.5 text-right">{(d.images || []).filter(i => i.kind === 'GENERIC').length}</td></tr>
              </tbody>
            </table>
            <div className="mt-1">Site: {d.base_url} · file names GEN_ART-COLOUR.jpg, 15-digit GEN_ART-COLOUR.jpg, GEN_ART.jpg.
              {d.sf_ok ? '' : ` Old SAP colour codes not read (${d.sf_err || 'Snowflake'}): only the ARS colour was tried.`}</div>
          </details>
        )}
      </div>
      {full && cur && (
        <FullView imgs={imgs} sel={selN} setSel={setSel} ga={ga} broken={broken} setBroken={setBroken}
                  optFiles={optFiles} note={fullNote} loading={state.loading} onRefresh={() => load(true)}
                  onWindow={closeFull} onClose={onClose} />
      )}
      {full && !cur && state.loading && createPortal(
        <div className="fixed inset-0 z-[130] bg-black flex items-center justify-center gap-2 text-sm text-gray-300"
             onClick={(e) => { e.stopPropagation(); onClose() }}>
          <Loader2 size={18} className="animate-spin" /> Looking for the picture of {ga}{clr ? ` · ${clr}` : ''}…
        </div>,
        document.body,
      )}
    </div>,
    document.body,
  )
}

// The picture icon beside a GEN_ART (click → the window). Stops the click so the row's own link / drill
// does not fire too.
export function ArticleImageButton({ ga, clr, className = '', size = 12 }) {
  const [open, setOpen] = useState(false)
  if (!ga) return null
  return (
    <>
      <button type="button" title={`Picture of ${ga}${clr ? ` ${clr}` : ''} (article master)`}
              onClick={(e) => { e.preventDefault(); e.stopPropagation(); setOpen(true) }}
              className={`inline-flex items-center align-middle ml-1 p-0.5 rounded text-gray-400 hover:text-indigo-600 hover:bg-indigo-50 ${className}`}>
        <ImageIcon size={size} />
      </button>
      {open && <ArticleImageWindow ga={ga} clr={clr} onClose={() => setOpen(false)} />}
    </>
  )
}

export default ArticleImageButton
