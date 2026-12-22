/**
 * Season (SSN) of articles — the SSN column every report table gets (user 2026-12-09: "add ssn column in all
 * reports"; Table Standard 3.10). GhTable adds the column next to GEN_ART (after CLR when it follows) or
 * VAR_ART / ARTICLE_NUMBER when a table on a report page (/reports/…) has article rows and no SSN of its own;
 * a hover card with option rows can use ssnOf / askSsn too.
 * Values: POST /article-ssn (backend/app/services/article_ssn.py) — the article master vw_master_product.SSN as
 * it is today: an option (GEN_ART × CLR) = the season most of its articles carry (NA / blank left out), a colour
 * the master does not know = its GEN_ART's, a VAR_ART = its own. Asked in batches, kept for the browser session.
 */
import { useEffect, useState } from 'react'
import { articleSsnAPI } from '../../services/api'

const opt = new Map()                     // 'GA|CLR' → season
const ga = new Map()                      // 'GA' → season ('' = not in the master)
const art = new Map()                     // 'ART' → season ('' = not in the master)
const asked = { ga: new Set(), art: new Set() }
const queue = { ga: new Set(), art: new Set() }
const listeners = new Set()
let timer = null
let busy = false

const norm = (v) => {
  const n = Number(String(v ?? '').trim())
  return Number.isFinite(n) && n > 0 ? String(Math.trunc(n)) : null
}
const clrKey = (c) => String(c ?? '').trim().toUpperCase()

// ask for the seasons of these GEN_ARTs / articles (once each per session)
export function askSsn({ gas = [], arts = [] }) {
  let added = false
  for (const g of gas) { const k = norm(g); if (k && !asked.ga.has(k)) { asked.ga.add(k); queue.ga.add(k); added = true } }
  for (const a of arts) { const k = norm(a); if (k && !asked.art.has(k)) { asked.art.add(k); queue.art.add(k); added = true } }
  if (added && !timer && !busy) timer = setTimeout(flush, 80)
}

async function flush() {
  timer = null
  const g = [...queue.ga].slice(0, 2000)
  const a = [...queue.art].slice(0, 1000)
  g.forEach(k => queue.ga.delete(k))
  a.forEach(k => queue.art.delete(k))
  if (!g.length && !a.length) return
  busy = true
  try {
    const r = await articleSsnAPI.lookup({ gen_arts: g, articles: a })
    const d = r.data?.data || {}
    Object.entries(d.opt || {}).forEach(([k, v]) => opt.set(k, v))
    Object.entries(d.ga || {}).forEach(([k, v]) => ga.set(k, v))
    Object.entries(d.art || {}).forEach(([k, v]) => art.set(k, v))
    g.forEach(k => { if (!ga.has(k)) ga.set(k, '') })
    a.forEach(k => { if (!art.has(k)) art.set(k, '') })
  } catch {
    g.forEach(k => asked.ga.delete(k))                  // asked again by the next table that needs them
    a.forEach(k => asked.art.delete(k))
  } finally {
    busy = false
  }
  listeners.forEach(f => f())
  if (queue.ga.size || queue.art.size) timer = setTimeout(flush, 0)
}

// the season of an option (ga + clr), a GEN_ART (ga) or an article (art): undefined = not known yet, '' = none
export function ssnOf({ ga: g, clr, art: a }) {
  if (a != null && a !== '') {
    const k = norm(a)
    return k ? art.get(k) : ''
  }
  const k = norm(g)
  if (!k) return ''
  const o = clr != null ? opt.get(`${k}|${clrKey(clr)}`) : undefined
  return o !== undefined ? o : ga.get(k)
}

// re-render when seasons arrive
export function useSsnVersion() {
  const [v, setV] = useState(0)
  useEffect(() => {
    const f = () => setV(x => x + 1)
    listeners.add(f)
    return () => { listeners.delete(f) }
  }, [])
  return v
}

// ── the column GhTable adds ─────────────────────────────────────────────────────────────────────
// column keys in any case (UPC: gen_art / clr / article; Open BDC: article_number)
const GA_KEYS = ['GEN_ART_NUMBER', 'GEN_ART']
const ART_KEYS = ['VAR_ART', 'ARTICLE_NUMBER', 'ARTICLE', 'MATNR']
const CLR_KEYS = ['CLR', 'COLOR', 'COLOUR']
const up = (k) => String(k ?? '').toUpperCase()
export const SSN_TIP = 'Season of the article (SSN) from the article master, vw_master_product, as it is today.\n'
  + 'An option (GEN_ART × CLR) = the season most of its articles carry (NA / blank left out); NA = not set. '
  + 'A VAR_ART = its own. Added to every report table with article rows.'

// an article number: 8 digits or more (GEN_ART 10, VAR_ART 10–13) — a column named VAR_ART that counts
// articles (Size Swap) holds small numbers and gets no SSN
const isArticleNo = (v) => /^\d{8,}$/.test(String(v ?? '').trim().replace(/\.0+$/, ''))

// where a table gets SSN: null when it has one already or no article column (by key, and its first values are
// article numbers); on = the table's ssn prop (true / false), else on report pages (/reports/…)
export function ssnSpotOf(columns, on, rows) {
  if (on === false) return null
  if (on !== true && !(typeof window !== 'undefined' && window.location.pathname.startsWith('/reports'))) return null
  if (!columns?.length || columns.some(c => String(c.key).toUpperCase() === 'SSN')) return null
  const i = columns.findIndex(c => {
    if (!GA_KEYS.includes(up(c.key)) && !ART_KEYS.includes(up(c.key))) return false
    const vals = []
    for (const r of rows || []) {
      const v = r?.[c.key]
      if (v != null && v !== '') vals.push(v)
      if (vals.length >= 20) break
    }
    return vals.length > 0 && vals.filter(isArticleNo).length * 2 > vals.length
  })
  if (i < 0) return null
  const key = columns[i].key
  const kind = GA_KEYS.includes(up(key)) ? 'ga' : 'art'
  const next = columns[i + 1]
  const clrNext = kind === 'ga' && next && CLR_KEYS.includes(up(next.key))
  const clr = clrNext ? next.key : (columns.find(c => CLR_KEYS.includes(up(c.key)))?.key || 'CLR')
  return { key, kind, clr, after: clrNext ? i + 1 : i }
}

const keyOf = (spot, r) => (spot.kind === 'ga' ? { ga: r[spot.key], clr: r[spot.clr] ?? r.CLR ?? r.clr } : { art: r[spot.key] })
// a row's season at the table's spot (undefined = not known yet) — tables that are not GhTable
export const ssnForRow = (spot, r) => ssnOf(keyOf(spot, r))

// ask for the seasons of a table's rows (its first 20,000 keys of each kind at once; more as the user narrows)
export function askSsnForRows(spot, rows) {
  if (!spot || !rows?.length) return
  const seen = new Set()
  for (const r of rows) {
    const v = r?.[spot.key]
    if (v == null || v === '') continue
    seen.add(v)
    if (seen.size >= 20000) break
  }
  askSsn(spot.kind === 'ga' ? { gas: [...seen] } : { arts: [...seen] })
}

// the table's columns with SSN put in at the spot
export function withSsnColumn(columns, spot, ver) {
  const col = {
    key: 'SSN', label: 'SSN', tip: SSN_TIP, _ssnVer: ver,
    value: r => (r._group ? '' : (ssnOf(keyOf(spot, r)) ?? '')),
    render: r => {
      if (r._group) return ''
      const s = ssnOf(keyOf(spot, r))
      return s === undefined ? <span className="text-gray-300">…</span> : (s || '—')
    },
  }
  return [...columns.slice(0, spot.after + 1), col, ...columns.slice(spot.after + 1)]
}
