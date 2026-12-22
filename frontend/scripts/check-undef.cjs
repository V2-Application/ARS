// Names used but never declared — what ESLint's no-undef would flag. Such a name builds fine
// and only throws "x is not defined" when that code runs (2026-11-06: UPC Store Tracking's
// popup tables used canExport without declaring it → the whole page showed "Page Error").
// run: node scripts/check-undef.cjs        (exit 1 and a list when anything is undeclared)
// backend/tests/test_frontend_undefined_names.py runs it with the backend tests.
const path = require('path')
const fs = require('fs')

const fe = path.resolve(__dirname, '..')
const req = (m) => require(path.join(fe, 'node_modules', m))
const parser = req('@babel/parser')
const traverse = req('@babel/traverse').default

const GLOBALS = new Set(Object.getOwnPropertyNames(globalThis))
;`window document navigator localStorage sessionStorage location history alert confirm prompt
  requestAnimationFrame cancelAnimationFrame requestIdleCallback cancelIdleCallback
  Blob File FileReader FormData Image HTMLElement HTMLInputElement Element Node NodeFilter Event CustomEvent
  KeyboardEvent MouseEvent PointerEvent ResizeObserver IntersectionObserver MutationObserver getComputedStyle
  Headers Request Response WebSocket EventSource Notification DOMParser XMLSerializer XMLHttpRequest
  matchMedia innerWidth innerHeight scrollTo scrollX scrollY open close print screen devicePixelRatio Worker
  caches indexedDB DataTransfer ClipboardItem CSS getSelection Range Selection SVGElement MediaQueryList
  __ARS_BUILD__ __APP_VERSION__`.split(/\s+/).forEach(x => x && GLOBALS.add(x))

const walk = (d) => fs.readdirSync(d, { withFileTypes: true }).flatMap(e =>
  e.isDirectory() ? walk(path.join(d, e.name)) : /\.(jsx?|mjs)$/.test(e.name) ? [path.join(d, e.name)] : [])

const src = path.join(fe, 'src')
const files = walk(src)
const bad = []
for (const f of files) {
  let ast
  try {
    ast = parser.parse(fs.readFileSync(f, 'utf8'), { sourceType: 'module', plugins: ['jsx'] })
  } catch (e) { bad.push(`${path.relative(src, f)}: cannot parse — ${e.message}`); continue }
  traverse(ast, {
    ReferencedIdentifier(p) {
      const n = p.node.name
      if (p.isJSXIdentifier() && !/^[A-Z]/.test(n)) return          // <div>, not a variable
      if (p.scope.hasBinding(n, true) || GLOBALS.has(n) || n === 'arguments') return
      bad.push(`${path.relative(src, f)}:${p.node.loc.start.line}  ${n} is not defined`)
    },
  })
}
if (bad.length) {
  console.error(bad.join('\n'))
  console.error(`\n${bad.length} undeclared name(s) in ${files.length} files`)
  process.exit(1)
}
console.log(`ok — ${files.length} files, no undeclared names`)
