/**
 * Header catalog — every table header written in the code, for Settings › Header names (user, 2026-11-30:
 * "header names only showing MSA alloc and MSA option status. I want to implement complete application … in every
 * where existing and upcoming tables").
 *
 * The directory learns a table when a browser draws it; this scan adds the headers no one has opened yet. It reads
 * the source (no build output), so a table added tomorrow is listed the next time Vite starts or builds — nothing to
 * register by hand. Vite serves the result as two virtual modules (vite.config.js `headerCatalogPlugin`):
 *   virtual:header-routes   the app's page paths (small; HeaderNamesLayer names a page's tables by its route)
 *   virtual:header-catalog  { routes, tables: [{ table_id, kind, label, page, file, columns: [{ key, label }] }] }
 *
 * What it finds (the same ids and keys the screen uses, so a name set here shows on the table):
 *   - GhTable: id + prefsPrefix → table id, columns given as an array of { key, label } written in the file
 *     (through a const / useMemo / spread / filter). Columns built at run time come in when the table is opened.
 *   - Any other table (<th> in the JSX): the page's route → table id "page:<route>", key = the header's own text
 *     (text written in the JSX, or a .map over a list of strings / objects written in the file).
 *   - AG Grid headers are not in the code (they come from the data) — they come in when the page is opened.
 * Without @babel/parser (it comes with @vitejs/plugin-react) the catalog is empty and the directory lists only
 * the tables people have opened.
 */
import fs from 'node:fs'
import path from 'node:path'
import { createRequire } from 'node:module'

const require = createRequire(import.meta.url)
let parser = null
try { parser = require('@babel/parser') } catch { parser = null }

const EXT = ['.jsx', '.js', '.tsx', '.ts']
// files whose headers are drawn from props (they are the shared tables themselves)
const SKIP_FILES = new Set(['components/reports/GhTable.jsx', 'components/reports/HoverTable.jsx'])
const SKIP_TAGS = new Set(['select', 'option', 'textarea', 'svg', 'script', 'style', 'input'])
const HAS_WORD = /[\p{L}\p{N}]/u
const MAX_LABEL = 120

const norm = (s) => String(s).replace(/\s+/g, ' ').trim()
const rel = (src, f) => path.relative(src, f).split(path.sep).join('/')

function listFiles(dir, out = []) {
  for (const e of fs.readdirSync(dir, { withFileTypes: true })) {
    if (e.name.startsWith('.') || e.name === 'node_modules' || e.name === 'generated') continue
    const p = path.join(dir, e.name)
    if (e.isDirectory()) listFiles(p, out)
    else if (EXT.includes(path.extname(e.name))) out.push(p)
  }
  return out
}

function parse(code) {
  return parser.parse(code, { sourceType: 'module', plugins: ['jsx'], errorRecovery: true })
}

function resolveImport(src, fromFile, spec) {
  let base
  if (spec.startsWith('@/')) base = path.join(src, spec.slice(2))
  else if (spec.startsWith('.')) base = path.resolve(path.dirname(fromFile), spec)
  else return null
  for (const c of [base, ...EXT.map(x => base + x), ...EXT.map(x => path.join(base, 'index' + x))]) {
    try { if (fs.statSync(c).isFile()) return c } catch { /* next */ }
  }
  return null
}

// walk every node with its ancestors (no @babel/traverse needed)
function walk(node, fn, anc = []) {
  if (!node || typeof node.type !== 'string') return
  fn(node, anc)
  anc.push(node)
  for (const k of Object.keys(node)) {
    if (k === 'loc' || k === 'start' || k === 'end' || k === 'leadingComments' || k === 'trailingComments' || k === 'extra') continue
    const v = node[k]
    if (Array.isArray(v)) { for (const x of v) if (x && typeof x.type === 'string') walk(x, fn, anc) }
    else if (v && typeof v.type === 'string') walk(v, fn, anc)
  }
  anc.pop()
}

const jsxName = (n) => {
  const o = n?.openingElement?.name
  if (!o) return null
  if (o.type === 'JSXIdentifier') return o.name
  if (o.type === 'JSXMemberExpression') return `${o.object?.name}.${o.property?.name}`
  return null
}
const attr = (el, name) => el.openingElement.attributes.find(a => a.type === 'JSXAttribute' && a.name?.name === name)
const strOf = (n) => {
  if (!n) return null
  if (n.type === 'StringLiteral') return n.value
  if (n.type === 'TemplateLiteral' && !n.expressions.length) return n.quasis.map(q => q.value.cooked).join('')
  if (n.type === 'JSXExpressionContainer') return strOf(n.expression)
  return null
}
const propOf = (obj, name) => obj?.properties?.find(p => p.type === 'ObjectProperty' && !p.computed &&
  ((p.key.type === 'Identifier' && p.key.name === name) || (p.key.type === 'StringLiteral' && p.key.value === name)))

// the inits a name has in the nearest scope around the JSX (a page file often has several `const cols` — one per
// component); falls back to every const of that name in the file
const FN = new Set(['FunctionDeclaration', 'FunctionExpression', 'ArrowFunctionExpression', 'ClassMethod', 'ObjectMethod'])
function declsIn(scope, name) {
  const out = []
  const visit = (n) => {
    if (!n || typeof n.type !== 'string') return
    if (n.type === 'VariableDeclarator') { if (n.id.type === 'Identifier' && n.id.name === name && n.init) out.push(n.init); visit(n.init); return }
    if (FN.has(n.type) && n !== scope) return
    for (const k of Object.keys(n)) {
      if (k === 'loc' || k === 'start' || k === 'end' || k.endsWith('Comments') || k === 'extra') continue
      const v = n[k]
      if (Array.isArray(v)) v.forEach(visit); else if (v && typeof v.type === 'string') visit(v)
    }
  }
  visit(scope.type === 'File' ? scope.program : scope.body || scope)
  return out
}
function scoped(anc, consts) {
  const scopes = anc.filter(a => FN.has(a.type) || a.type === 'File').reverse()
  const memo = {}
  return new Proxy({}, { get(_, name) {
    if (typeof name !== 'string') return undefined
    if (name in memo) return memo[name]
    for (const sc of scopes) { const d = declsIn(sc, name); if (d.length) return (memo[name] = d) }
    return (memo[name] = consts[name] || [])
  } })
}
const strIn = (n, env) => {
  const s = strOf(n)
  if (s != null) return s
  const e = n?.type === 'JSXExpressionContainer' ? n.expression : n
  if (e?.type === 'Identifier') for (const init of env[e.name] || []) { const v = strOf(init); if (v != null) return v }
  return null
}

// ── one file: its imports, the names it binds to files, its consts ────────────────────────────────────────
function indexFile(src, file, ast) {
  const imports = new Set()
  const binds = {}          // local name → file
  const consts = {}         // name → [init node]
  walk(ast, (n) => {
    if (n.type === 'ImportDeclaration') {
      const f = resolveImport(src, file, n.source.value)
      if (f) { imports.add(f); for (const s of n.specifiers) binds[s.local.name] = f }
    } else if (n.type === 'CallExpression' && n.callee.type === 'Import' && n.arguments[0]?.type === 'StringLiteral') {
      const f = resolveImport(src, file, n.arguments[0].value)
      if (f) imports.add(f)
    } else if (n.type === 'VariableDeclarator' && n.id.type === 'Identifier' && n.init) {
      (consts[n.id.name] ||= []).push(n.init)
      // const X = lazy(() => import('@/pages/X'))
      const init = n.init
      if (init.type === 'CallExpression' && init.callee.name === 'lazy') {
        let imp = null
        walk(init, (m) => { if (!imp && m.type === 'CallExpression' && m.callee.type === 'Import' && m.arguments[0]?.type === 'StringLiteral') imp = m.arguments[0].value })
        const f = imp && resolveImport(src, file, imp)
        if (f) binds[n.id.name] = f
      }
    }
  })
  return { imports, binds, consts }
}

// ── routes (App.jsx): path → page file ────────────────────────────────────────────────────────────────────
function routesOf(src, appFile, ast, binds) {
  const out = []
  const visit = (el, parent) => {
    if (el.type !== 'JSXElement') return
    if (jsxName(el) === 'Route') {
      const p = strOf(attr(el, 'path')?.value)
      const isIndex = !!attr(el, 'index')
      let full = parent
      if (p != null) full = p.startsWith('/') ? p : `${parent.replace(/\/$/, '')}/${p}`
      else if (isIndex) full = parent || '/'
      // the page component inside element={…}: the first JSX element bound to a file under pages/
      const elx = attr(el, 'element')?.value?.expression
      let page = null
      if (elx) walk(elx, (m) => {
        if (page || m.type !== 'JSXElement') return
        const f = binds[jsxName(m)]
        if (f && rel(src, f).startsWith('pages/')) page = f
      })
      if (page && p !== '*') out.push({ path: full || '/', file: rel(src, page) })
      for (const ch of el.children) visit(ch, full || '/')
      return
    }
    for (const ch of el.children || []) visit(ch, parent)
  }
  walk(ast, (n, anc) => {
    if (n.type === 'JSXElement' && jsxName(n) === 'Routes' && !anc.some(a => a.type === 'JSXElement' && jsxName(a) === 'Routes'))
      for (const ch of n.children) visit(ch, '')
  })
  return out
}

/** The app's page paths only (fast: one file) — for HeaderNamesLayer. */
export function buildRoutes(src) {
  if (!parser) return []
  const appFile = path.join(src, 'App.jsx')
  try {
    const ast = parse(fs.readFileSync(appFile, 'utf8'))
    const { binds } = indexFile(src, appFile, ast)
    return [...new Set(routesOf(src, appFile, ast, binds).map(r => r.path))]
  } catch { return [] }
}

// ── GhTable columns written in the file ───────────────────────────────────────────────────────────────────
function columnsFrom(node, consts, depth = 0, out = []) {
  if (!node || depth > 6) return out
  switch (node.type) {
    case 'ArrayExpression':
      for (const e of node.elements) {
        if (!e) continue
        if (e.type === 'ObjectExpression') {
          const k = strOf(propOf(e, 'key')?.value)
          if (k == null || k === '') continue
          const l = strOf(propOf(e, 'label')?.value)
          out.push({ key: k, label: l != null ? l : k })
        } else if (e.type === 'SpreadElement') columnsFrom(e.argument, consts, depth + 1, out)
        else if (e.type === 'ConditionalExpression' || e.type === 'LogicalExpression') columnsFrom({ type: 'ArrayExpression', elements: [e.consequent || e.right, e.alternate].filter(Boolean) }, consts, depth + 1, out)
      }
      break
    case 'Identifier':
      for (const init of consts[node.name] || []) columnsFrom(init, consts, depth + 1, out)
      break
    case 'ConditionalExpression': columnsFrom(node.consequent, consts, depth + 1, out); columnsFrom(node.alternate, consts, depth + 1, out); break
    case 'LogicalExpression': columnsFrom(node.right, consts, depth + 1, out); break
    case 'ArrowFunctionExpression': case 'FunctionExpression':
      if (node.body.type !== 'BlockStatement') columnsFrom(node.body, consts, depth + 1, out)
      else walk(node.body, (m) => { if (m.type === 'ReturnStatement') columnsFrom(m.argument, consts, depth + 1, out) })
      break
    case 'CallExpression': {
      const c = node.callee
      if (c.type === 'Identifier' && c.name === 'useMemo') columnsFrom(node.arguments[0], consts, depth + 1, out)
      else if (c.type === 'MemberExpression' && ['filter', 'slice', 'concat'].includes(c.property?.name)) {
        columnsFrom(c.object, consts, depth + 1, out)
        if (c.property.name === 'concat') for (const a of node.arguments) columnsFrom(a, consts, depth + 1, out)
      }
      break
    }
    case 'ObjectExpression': case 'SpreadElement': break
    default: break
  }
  return out
}

// ── a plain <th>: its text, or the strings / labels of the .map it sits in ───────────────────────────────
function textParts(node, parts, dyn) {
  for (const ch of node.children || []) {
    if (ch.type === 'JSXText') parts.push(ch.value)
    else if (ch.type === 'JSXExpressionContainer') {
      const s = strOf(ch.expression)
      if (s != null) parts.push(s)
      else if (ch.expression.type !== 'JSXEmptyExpression') dyn.push(ch.expression)
    } else if (ch.type === 'JSXElement') {
      const nm = jsxName(ch)
      if (!nm || SKIP_TAGS.has(nm.toLowerCase())) continue
      if (nm === 'br') { parts.push(' '); continue }
      if (/^[a-z]/.test(nm)) textParts(ch, parts, dyn)           // span / button / div: their text is the header's
      // a component (an icon, a tip) is not header text
    } else if (ch.type === 'JSXFragment') textParts(ch, parts, dyn)
  }
}
const labelOfParts = (parts) => norm(parts.filter(p => HAS_WORD.test(p)).map(norm).join(' '))

// values a .map callback's first parameter takes, for the expression used in the <th>
function mapValues(expr, anc, consts) {
  for (let i = anc.length - 1; i >= 0; i--) {
    const fn = anc[i]
    if (fn.type !== 'ArrowFunctionExpression' && fn.type !== 'FunctionExpression') continue
    const call = anc[i - 1]
    if (!call || call.type !== 'CallExpression' || call.callee.type !== 'MemberExpression' || call.callee.property?.name !== 'map') continue
    const prm = fn.params[0]
    if (!prm || prm.type !== 'Identifier') return null
    let arr = call.callee.object
    if (arr.type === 'Identifier') arr = (consts[arr.name] || []).find(x => x.type === 'ArrayExpression') || null
    if (!arr || arr.type !== 'ArrayExpression') return null
    // {h} → each string; {h.label} / {h[1]} → that field of each item
    let pick = null
    if (expr.type === 'Identifier' && expr.name === prm.name) pick = (e) => strOf(e)
    else if (expr.type === 'MemberExpression' && expr.object.type === 'Identifier' && expr.object.name === prm.name) {
      if (!expr.computed && expr.property.type === 'Identifier') pick = (e) => (e.type === 'ObjectExpression' ? strOf(propOf(e, expr.property.name)?.value) : null)
      else if (expr.computed && expr.property.type === 'NumericLiteral') pick = (e) => (e.type === 'ArrayExpression' ? strOf(e.elements[expr.property.value]) : null)
    }
    if (!pick) return null
    const vals = arr.elements.map(e => (e ? pick(e) : null)).filter(v => v != null)
    return vals.length ? vals : null
  }
  return null
}

/** Every header written in the code: { routes, tables, files, ms }. */
export function buildHeaderCatalog(src) {
  const t0 = Date.now()
  if (!parser) return { routes: [], tables: [], files: 0, ms: 0, note: '@babel/parser not found' }
  const files = listFiles(src)
  const info = {}
  for (const f of files) {
    try { const ast = parse(fs.readFileSync(f, 'utf8')); info[f] = { ast, ...indexFile(src, f, ast) } } catch { /* skip a file that does not parse */ }
  }
  const appFile = path.join(src, 'App.jsx')
  const routes = info[appFile] ? routesOf(src, appFile, info[appFile].ast, info[appFile].binds) : []
  // the pages each file is drawn on: from every routed page down its imports (not back up through App / layout)
  const pagesOf = {}
  const stop = new Set([appFile, path.join(src, 'main.jsx')])
  for (const r of routes) {
    const start = path.join(src, r.file)
    const seen = new Set([start]); const q = [start]
    while (q.length) {
      const f = q.shift()
      ;(pagesOf[f] ||= new Set()).add(r.path)
      for (const g of info[f]?.imports || []) if (!seen.has(g) && !stop.has(g) && !rel(src, g).startsWith('components/layout/')) { seen.add(g); q.push(g) }
    }
  }
  const ghText = fs.existsSync(path.join(src, 'components/reports/GhTable.jsx')) ? fs.readFileSync(path.join(src, 'components/reports/GhTable.jsx'), 'utf8') : ''
  const DEFAULT_PREFIX = (ghText.match(/prefsPrefix\s*=\s*'([^']*)'/) || [])[1] || ''

  const tables = new Map()
  const add = (tid, meta, cols) => {
    if (!cols.length) return
    const t = tables.get(tid) || { table_id: tid, ...meta, columns: [] }
    const have = new Set(t.columns.map(c => c.key))
    for (const c of cols) if (c.key && !have.has(c.key) && c.key.length <= 200) { t.columns.push(c); have.add(c.key) }
    tables.set(tid, t)
  }
  for (const f of files) {
    const it = info[f]
    const rf = rel(src, f)
    if (!it || SKIP_FILES.has(rf)) continue
    const pages = [...(pagesOf[f] || [])].sort()
    walk(it.ast, (n, anc) => {
      if (n.type !== 'JSXElement') return
      const nm = jsxName(n)
      if (nm === 'GhTable') {
        const env = scoped([it.ast, ...anc], it.consts)
        const id = strIn(attr(n, 'id')?.value, env)
        if (!id) return
        const pref = attr(n, 'prefsPrefix') ? strIn(attr(n, 'prefsPrefix').value, env) : DEFAULT_PREFIX
        if (pref == null) return
        const colsAttr = attr(n, 'columns')?.value?.expression
        const cols = colsAttr ? columnsFrom(colsAttr, env) : []
        add(pref + id, { kind: 'report', label: strIn(attr(n, 'csvName')?.value, env) || id, page: pages[0] || null, file: rf }, cols)
      } else if (nm === 'th' && pages.length && !anc.some(a => a.type === 'JSXElement' && jsxName(a) === 'tbody')) {
        const parts = [], dyn = []
        textParts(n, parts, dyn)
        let labels = []
        if (!dyn.length) labels = [labelOfParts(parts)]
        else if (dyn.length === 1) {
          const vals = mapValues(dyn[0], anc, scoped([it.ast, ...anc], it.consts))
          if (vals) labels = vals.map(v => labelOfParts([...parts, v]))
        }
        labels = labels.filter(l => l && l.length <= MAX_LABEL)
        for (const pg of pages) add(`page:${pg}`, { kind: 'page', label: `Tables on ${pg}`, page: pg, file: rf }, labels.map(l => ({ key: l, label: l })))
      }
    })
  }
  return { routes, tables: [...tables.values()].sort((a, b) => String(a.page).localeCompare(String(b.page)) || a.table_id.localeCompare(b.table_id)),
           files: files.length, ms: Date.now() - t0 }
}

// node scripts/headerCatalog.mjs → a summary (and --json for everything)
if (process.argv[1] && path.resolve(process.argv[1]) === path.resolve(new URL(import.meta.url).pathname.replace(/^\/(\w:)/, '$1'))) {
  const src = path.resolve(path.dirname(new URL(import.meta.url).pathname.replace(/^\/(\w:)/, '$1')), '../src')
  const c = buildHeaderCatalog(src)
  if (process.argv.includes('--json')) console.log(JSON.stringify(c, null, 1))
  else {
    const n = c.tables.reduce((s, t) => s + t.columns.length, 0)
    console.log(`${c.files} files, ${c.routes.length} routes, ${c.tables.length} tables (${c.tables.filter(t => t.kind === 'report').length} report, ${c.tables.filter(t => t.kind === 'page').length} page), ${n} headers, ${c.ms} ms`)
  }
}
