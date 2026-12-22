/**
 * Header names on EVERY table of the application (user, 2026-11-30: "header names only showing MSA alloc and MSA
 * option status … rename working only MSA report. I want to implement in every where existing and upcoming tables").
 *
 * GhTable does header names itself (Table Standard 3.9). This layer, mounted once in the app layout, does the same for
 * every other table on the screen — a plain <table> with <th> headers or an AG Grid — so a table a page draws today
 * or adds tomorrow gets it without any code:
 *   - every user sees the shown name an admin gave a header (the page's text is swapped on the screen only; the page,
 *     its sort, filters, exports and data keep the page's own header);
 *   - every browser tells Settings › Header names the headers it draws (once per session per table);
 *   - ADMIN / SUPER_ADMIN double-click a header, or right-click › Rename header / Back to the default name / Header
 *     names directory. Admins see a line under a renamed header; Display › Header names: Default (GhTable) shows the
 *     page's own names on their screen here too;
 *   - every user's hover on a renamed header shows a card: shown name, default name, internal name, where it applies.
 *
 * Which table, which column — a plain table has no column keys, so:
 *   table id  = data-table-id="…" on the table or around it, else "page:<route>" (every such table of the page)
 *   column    = the header's own text as the page writes it (AG Grid: its col-id)
 * so "STORES" renamed on a page reads the new name on every plain table of that page with that header. Give a table
 * data-table-id to name its headers on their own; data-hn-skip on a table (or around it) leaves it out. Hover cards
 * (HoverTable, tooltips) and GhTable (data-hn-own) are left out. A header row of figures (totals) is not a header.
 *
 * Only the text on the screen changes: the layer sets the text of the header's own text nodes (never adds or removes
 * nodes, so React keeps working) and puts it back when the page redraws the header or the name is cleared.
 */
import { useEffect, useRef, useState } from 'react'
import { useLocation, useNavigate, matchPath } from 'react-router-dom'
import toast from 'react-hot-toast'
import { Pencil, RotateCcw, BookOpen } from 'lucide-react'
import ROUTES from 'virtual:header-routes'
import { useTablePrefs, tablePrefs, allTablesDisplay, setColNames, reportColumns } from '@/store/tablePrefs'
import { promptDialog } from '@/components/ui/ConfirmDialog'
import { FloatCard, HoverTable, nameRows } from '@/components/reports/HoverTable'

// the route a path belongs to (static routes first), so /tables/ABC and /tables/XYZ share "page:/tables/:tableName"
const ORDERED = [...(Array.isArray(ROUTES) ? ROUTES : [])].sort((a, b) => (a.includes(':') - b.includes(':')) || b.length - a.length)
export function pageIdOf(pathname) {
  for (const r of ORDERED) {
    try { if (matchPath({ path: r, end: true }, pathname)) return r } catch { /* not a pattern */ }
  }
  return pathname.replace(/\/\d+(?=\/|$)/g, '/:n') || '/'
}
export const pageTableId = (pathname) => `page:${pageIdOf(pathname)}`

const HAS_WORD = /[\p{L}\p{N}]/u
// a header row of figures (a TOTAL row in the head: "1.43 L", "90.2%", "4,799/10,395") is not a header name
const FIGURE = /^[-+−]?[\d.,]+\s*(%|k|K|L|Cr|M)?(\s*\/\s*[-+−]?[\d.,]+\s*(%|k|K|L|Cr|M)?)?$/
const SKIP_TAGS = new Set(['SELECT', 'OPTION', 'TEXTAREA', 'INPUT', 'SCRIPT', 'STYLE', 'svg', 'SVG'])
const LEAVE_OUT = '[data-hn-own], [data-hn-skip], [role="tooltip"], .fixed.pointer-events-none'
const MAX_COLS = 600       // the server's limit per table
const MAX_LABEL = 120
const norm = (s) => String(s).replace(/\s+/g, ' ').trim()

// text node → { o: the page's own text, a: the text the layer put there }
const mine = new WeakMap()
function readText(root) {
  const out = []
  const w = document.createTreeWalker(root, NodeFilter.SHOW_TEXT, {
    acceptNode(n) {
      for (let p = n.parentNode; p && p !== root; p = p.parentNode) {
        if (SKIP_TAGS.has(p.nodeName) || (p.hasAttribute && p.hasAttribute('data-hn-skip'))) return NodeFilter.FILTER_REJECT
      }
      return NodeFilter.FILTER_ACCEPT
    },
  })
  for (let n = w.nextNode(); n; n = w.nextNode()) {
    const m = mine.get(n)
    let o = n.nodeValue
    if (m && n.nodeValue === m.a) o = m.o          // still the layer's text
    else if (m) mine.delete(n)                     // the page drew the header again
    out.push({ n, o })
  }
  return out
}
// the shown name in the first text node of the header's name (the rest emptied), or the page's text back
function putName(items, labs, name) {
  if (name) {
    labs.forEach((x, i) => {
      const a = i === 0 ? name : ''
      if (x.n.nodeValue !== a) x.n.nodeValue = a
      mine.set(x.n, { o: x.o, a })
    })
  } else {
    for (const x of items) {
      if (mine.has(x.n)) { if (x.n.nodeValue !== x.o) x.n.nodeValue = x.o; mine.delete(x.n) }
    }
  }
}
const setAttr = (el, k, v) => { if (v == null) { if (el.hasAttribute(k)) el.removeAttribute(k) } else if (el.getAttribute(k) !== v) el.setAttribute(k, v) }

/** One pass over the screen: names on, marks for admins, headers noted for the directory. True when new headers came. */
function scan(st, pathname, acc) {
  const mode = st.admin && allTablesDisplay().headerNames === 'default' ? 'default' : 'shown'
  const pid = pageIdOf(pathname)
  const pageTid = `page:${pid}`
  const names = st.colNames || {}
  let grew = false
  const one = (cell, root, colId) => {
    const items = readText(root)
    const labs = items.filter(x => HAS_WORD.test(x.o))
    const label = norm(labs.map(x => x.o).join(' '))
    const key = colId || label
    if (!label || label.length > MAX_LABEL || key.length > 200 || (!colId && FIGURE.test(label))) {
      putName(items, labs, null); setAttr(cell, 'data-hn-key', null); return
    }
    const tid = cell.closest('[data-table-id]')?.getAttribute('data-table-id') || pageTid
    const named = names[tid]?.[key] || null
    putName(items, labs, mode === 'shown' ? named : null)
    setAttr(cell, 'data-hn-key', key)
    setAttr(cell, 'data-hn-tid', tid)
    setAttr(cell, 'data-hn-default', label)
    setAttr(cell, 'data-hn-named', named ? '' : null)
    // (a renamed header's hover card — shown, default and internal name — is drawn by the layer on mouse over)
    let t = acc.get(tid)
    if (!t) acc.set(tid, (t = { page: pid, cols: new Map() }))
    if (!t.cols.has(key) && t.cols.size < MAX_COLS) { t.cols.set(key, label); grew = true }
  }
  for (const table of document.querySelectorAll('table')) {
    if (table.closest(LEAVE_OUT)) continue
    // header cells: the head's <th>, or the first row's <th> when the table has no <thead> (row headers are not columns)
    const cells = table.tHead ? table.tHead.querySelectorAll('th')
      : (table.rows[0] ? [...table.rows[0].cells].filter(c => c.tagName === 'TH') : [])
    for (const th of cells) one(th, th, null)
  }
  for (const cell of document.querySelectorAll('.ag-header-cell[col-id]')) {
    const tx = cell.querySelector('.ag-header-cell-text')
    if (tx && !cell.closest(LEAVE_OUT)) one(cell, tx, cell.getAttribute('col-id'))
  }
  return grew
}

const tableLabel = (tid) => (tid.startsWith('page:') ? `Tables on ${tid.slice(5)}` : tid)
function report(acc) {
  for (const [tid, t] of acc) {
    reportColumns(tid, [...t.cols].map(([key, label]) => ({ key, label })), { label: tableLabel(tid), page: t.page })
  }
}

export default function HeaderNamesLayer() {
  const tp = useTablePrefs()
  const { pathname } = useLocation()
  const navigate = useNavigate()
  const now = useRef({ tp, pathname })
  now.current = { tp, pathname }
  const kick = useRef(() => {})
  const [menu, setMenu] = useState(null)       // { tid, key, label, x, y } — right-click on a header (admins)
  const [hover, setHover] = useState(null)     // { at, title, rows } — the card of a renamed header under the mouse

  // every user: a renamed header shows a card (a table, Table Standard 7.3) with the name applied, the page's own name and
  // the internal name (user 2026-11-30: "changed name show me everywhere as hover or tooltips as applied and add internal also")
  useEffect(() => {
    let cur = null
    const hide = () => { if (cur) { cur = null; setHover(null) } }
    const over = (e) => {
      const el = e.target instanceof Element ? e.target : null
      const c = el?.closest('[data-hn-named]') || null
      if (c === cur) return
      cur = c
      if (!c || c.closest('[data-hn-own]')) { setHover(null); return }
      const tid = c.getAttribute('data-hn-tid'), key = c.getAttribute('data-hn-key'), label = c.getAttribute('data-hn-default')
      const st = tablePrefs()
      const name = st.colNames?.[tid]?.[key]
      if (!name) { setHover(null); return }
      const shownNow = !(st.admin && allTablesDisplay().headerNames === 'default')
      const r = c.getBoundingClientRect()
      const where = tid.startsWith('page:') ? `Every table on ${tid.slice(5)} with this header` : `This table (${tid})`
      setHover({ at: { x: r.left, y: r.bottom, top: r.top }, title: shownNow ? name : label,
                 rows: [...nameRows(name, label, key, shownNow), ['Applies to', where]] })
    }
    const out = (e) => { if (cur && !(e.relatedTarget instanceof Node && cur.contains(e.relatedTarget))) hide() }
    document.addEventListener('mouseover', over)
    document.addEventListener('mouseout', out)
    document.addEventListener('mousedown', hide, true)
    window.addEventListener('scroll', hide, true)
    return () => {
      document.removeEventListener('mouseover', over)
      document.removeEventListener('mouseout', out)
      document.removeEventListener('mousedown', hide, true)
      window.removeEventListener('scroll', hide, true)
    }
  }, [])

  // watch the screen: any change → one pass a moment later (at most every 150 ms, in an animation frame)
  useEffect(() => {
    const acc = new Map()
    let timer = 0, frame = 0, last = 0, rep = 0
    const run = () => {
      frame = 0; last = performance.now()
      const { tp: st, pathname: p } = now.current
      if (!st.loaded) return
      let grew = false
      try { grew = scan(st, p, acc) } catch { /* a page is never broken by its header names */ }
      if (grew) { clearTimeout(rep); rep = setTimeout(() => report(acc), 1500) }
    }
    const schedule = () => {
      if (timer || frame) return
      timer = setTimeout(() => { timer = 0; frame = requestAnimationFrame(run) }, Math.max(0, 150 - (performance.now() - last)))
    }
    kick.current = schedule
    const mo = new MutationObserver(schedule)
    mo.observe(document.body, { childList: true, subtree: true, characterData: true })
    schedule()
    return () => { mo.disconnect(); clearTimeout(timer); clearTimeout(rep); cancelAnimationFrame(frame) }
  }, [])
  // names changed, the admin's Shown / Default switch, another page → a pass now
  useEffect(() => { kick.current() }, [tp, pathname])
  useEffect(() => {
    document.body.toggleAttribute('data-hn-admin', !!tp.admin)
    return () => document.body.removeAttribute('data-hn-admin')
  }, [tp.admin])

  // admins: double-click or right-click a header of a table the layer looks after
  useEffect(() => {
    if (!tp.admin) return undefined
    const cellOf = (e) => {
      const el = e.target instanceof Element ? e.target : e.target?.parentElement
      if (!el || el.closest('input, textarea, select, [contenteditable="true"]')) return null
      const c = el.closest('[data-hn-key]')
      return c && !c.closest('[data-hn-own]') ? c : null
    }
    const infoOf = (c) => ({ tid: c.getAttribute('data-hn-tid'), key: c.getAttribute('data-hn-key'), label: c.getAttribute('data-hn-default') })
    const onDbl = (e) => {
      const c = cellOf(e)
      if (!c) return
      e.preventDefault()
      window.getSelection()?.removeAllRanges()
      setMenu(null)
      renameByDialog(infoOf(c))
    }
    const onCtx = (e) => {
      const c = cellOf(e)
      if (!c) return
      e.preventDefault()
      setMenu({ ...infoOf(c), x: e.clientX, y: e.clientY })
    }
    // a single click on a header waits a moment (then reaches the page: sort etc.), so a double-click renames without
    // sorting twice — like GhTable. Icon buttons, inputs and AG Grid's menu / filter / resize parts click at once.
    let pending = null
    const onClick = (e) => {
      if (e.hnReplay || e.button !== 0) return
      const c = cellOf(e)
      if (!c) return
      const el = e.target instanceof Element ? e.target : e.target?.parentElement
      if (el.closest('.ag-header-icon, .ag-header-cell-menu-button, .ag-header-cell-resize, .ag-header-cell-filter-button')) return
      const btn = el.closest('button, a, [role="button"]')
      if (btn && c.contains(btn) && !HAS_WORD.test(btn.textContent || '')) return
      e.stopPropagation()
      if (pending && pending.cell === c) { clearTimeout(pending.t); pending = null; return }   // the double-click's 2nd click
      if (pending) { clearTimeout(pending.t); pending.fire() }
      const init = { bubbles: true, cancelable: true, composed: true, view: window, button: 0, detail: 1, clientX: e.clientX, clientY: e.clientY,
                     screenX: e.screenX, screenY: e.screenY, shiftKey: e.shiftKey, ctrlKey: e.ctrlKey, altKey: e.altKey, metaKey: e.metaKey }
      const target = e.target
      const fire = () => { const ev = new MouseEvent('click', init); ev.hnReplay = true; target.dispatchEvent(ev) }
      pending = { cell: c, fire, t: setTimeout(() => { pending = null; fire() }, 260) }
    }
    document.addEventListener('click', onClick, true)
    document.addEventListener('dblclick', onDbl)
    document.addEventListener('contextmenu', onCtx)
    return () => {
      if (pending) clearTimeout(pending.t)
      document.removeEventListener('click', onClick, true)
      document.removeEventListener('dblclick', onDbl)
      document.removeEventListener('contextmenu', onCtx)
    }
  }, [tp.admin])   // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    if (!menu) return undefined
    const k = (e) => { if (e.key === 'Escape') setMenu(null) }
    document.addEventListener('keydown', k)
    return () => document.removeEventListener('keydown', k)
  }, [menu])

  const shownOf = (c) => tablePrefs().colNames?.[c.tid]?.[c.key] || ''
  const save = async (c, raw) => {
    const name = norm(raw ?? '')
    if (name.length > 60) { toast.error('A header name can have at most 60 characters'); return }
    const cur = shownOf(c)
    if (name === cur || (!cur && name === c.label)) return
    try {
      await setColNames([{ table_id: c.tid, col_key: c.key, name, default_label: c.label, table_label: tableLabel(c.tid), page: pageIdOf(window.location.pathname) }])
      toast.success(name ? `Header renamed for every user: ${name}` : `Header back to its default name: ${c.label}`)
    } catch { /* toast by api */ }
  }
  const renameByDialog = async (c) => {
    const cur = shownOf(c)
    const where = c.tid.startsWith('page:') ? 'on this page (every table here with this header)' : 'on this table'
    const v = await promptDialog({
      title: `Rename the header “${cur || c.label}”`,
      subtitle: `Every user sees the new name ${where}. Default name: ${c.label} · internal name: ${c.key}. Leave it empty for the default name.`,
      input: { label: 'Header name', defaultValue: cur, optional: true }, confirmLabel: 'Save name',
    })
    if (v !== null) await save(c, v)
  }

  const card = hover && !menu ? (
    <FloatCard at={hover.at} width={340} className="p-2">
      <HoverTable title={hover.title} rows={hover.rows} />
    </FloatCard>
  ) : null
  if (!menu) return card
  const named = !!shownOf(menu)
  return (
    <>
      <div onClick={() => setMenu(null)} onContextMenu={(e) => { e.preventDefault(); setMenu(null) }} className="fixed inset-0 z-[65]" />
      <div role="menu" style={{ left: Math.min(menu.x, window.innerWidth - 250), top: Math.min(menu.y + 4, window.innerHeight - 160) }}
           className="fixed z-[66] w-60 bg-white border border-gray-200 rounded-lg shadow-xl p-1 text-xs">
        <div className="px-2 py-1 text-[10px] text-gray-400 truncate">{named ? `${shownOf(menu)} · default ${menu.label}` : menu.label} · internal {menu.key}</div>
        <button role="menuitem" onClick={() => { const c = menu; setMenu(null); renameByDialog(c) }} className="flex items-center gap-1.5 w-full text-left px-2 py-1.5 rounded hover:bg-gray-50"><Pencil size={12} /> Rename header…</button>
        {named && <button role="menuitem" onClick={() => { const c = menu; setMenu(null); save(c, '') }} className="flex items-center gap-1.5 w-full text-left px-2 py-1.5 rounded hover:bg-gray-50"><RotateCcw size={12} /> Back to the default name</button>}
        <button role="menuitem" onClick={() => { const c = menu; setMenu(null); navigate(`/settings?tab=headerNames&q=${encodeURIComponent(c.tid)}`) }} className="flex items-center gap-1.5 w-full text-left px-2 py-1.5 rounded hover:bg-gray-50 text-gray-700"><BookOpen size={12} /> Header names directory</button>
        <div className="px-2 pt-1 pb-0.5 text-[10px] text-gray-400 border-t border-gray-100 mt-1">Admins: the name shows for every user. Double-click a header to rename it too.</div>
      </div>
    </>
  )
}
