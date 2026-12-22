// One clock for the whole app: India Standard Time (Asia/Kolkata, UTC+05:30,
// no daylight saving). Every date/time the UI shows goes through these helpers.
//
// What the API sends and how it is read:
//   • zoned ISO  "2026-10-17T07:04:58+00:00" / "...Z" / "...+05:30"
//       an exact instant → converted to IST. The backend zones every column it
//       stores in UTC (SAP pulls, Get Data, users/audit, jobs) — see
//       backend/app/core/ist_time.py.
//   • naive      "2026-10-17 12:34:58" / "2026-10-17T12:34:58.617"
//       already IST wall time (SQL Server SYSDATETIME() and the app server's
//       datetime.now() run on IST) → shown as-is, never shifted.
//   • date-only  "2026-10-17"
//       a business date → never shifted.
// The browser's own time zone plays no part.

export const IST_TZ = 'Asia/Kolkata'
export const IST_LABEL = 'IST'
const IST_OFFSET_MS = 330 * 60 * 1000
const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']

// date [T|space] time [.fraction] [Z | ±HH[:]MM]
const TS_RE = /^(\d{4})-(\d{2})-(\d{2})(?:[T ](\d{2}):(\d{2})(?::(\d{2})(?:[.,](\d+))?)?)?\s*(Z|[+-]\d{2}(?::?\d{2})?)?$/i

function offsetMs(tz) {
  if (!tz || tz.toUpperCase() === 'Z') return 0
  const sign = tz[0] === '-' ? -1 : 1
  const digits = tz.slice(1).replace(':', '')
  const h = Number(digits.slice(0, 2)) || 0
  const m = Number(digits.slice(2, 4)) || 0
  return sign * (h * 60 + m) * 60000
}

// → { ms, dateOnly } or null. ms is the UTC epoch of the instant.
function parse(v) {
  if (v === null || v === undefined || v === '') return null
  if (v instanceof Date) return isNaN(v.getTime()) ? null : { ms: v.getTime(), dateOnly: false }
  if (typeof v === 'number') return isFinite(v) ? { ms: v, dateOnly: false } : null
  const s = String(v).trim()
  const m = TS_RE.exec(s)
  if (m) {
    const [, y, mo, d, h, mi, sec, frac, tz] = m
    const ms = frac ? Number(frac.slice(0, 3).padEnd(3, '0')) : 0
    const wall = Date.UTC(+y, +mo - 1, +d, +(h || 0), +(mi || 0), +(sec || 0), ms)
    if (h === undefined && !tz) return { ms: wall - IST_OFFSET_MS, dateOnly: true }
    return { ms: tz ? wall - offsetMs(tz) : wall - IST_OFFSET_MS, dateOnly: false }
  }
  const t = Date.parse(s) // RFC 2822 and other zoned forms
  return isNaN(t) ? null : { ms: t, dateOnly: false }
}

/** The instant as a Date (naive strings read as IST), or null. */
export function toDate(v) {
  const p = parse(v)
  return p ? new Date(p.ms) : null
}

/** IST wall-clock parts of a value: { y, mo (1-12), d, h, mi, s }, or null. */
export function istParts(v) {
  const p = parse(v)
  if (!p) return null
  const w = new Date(p.ms + IST_OFFSET_MS)
  return {
    y: w.getUTCFullYear(), mo: w.getUTCMonth() + 1, d: w.getUTCDate(),
    h: w.getUTCHours(), mi: w.getUTCMinutes(), s: w.getUTCSeconds(),
  }
}

const p2 = (n) => String(n).padStart(2, '0')
const dateStr = (t) => `${p2(t.d)} ${MONTHS[t.mo - 1]} ${t.y}`
const timeStr = (t, seconds) => `${p2(t.h)}:${p2(t.mi)}${seconds ? ':' + p2(t.s) : ''}`

/**
 * "17 Oct 2026, 12:34:58 IST". A date-only value prints as just the date.
 * opts: seconds (default true), label (default true), fallback (default '—').
 * An unreadable value is returned as-is so nothing silently disappears.
 */
export function fmtDateTime(v, { seconds = true, label = true, fallback = '—' } = {}) {
  const p = parse(v)
  if (!p) return v === null || v === undefined || v === '' ? fallback : String(v)
  const t = istParts(p.ms)
  if (p.dateOnly) return dateStr(t)
  return `${dateStr(t)}, ${timeStr(t, seconds)}${label ? ' ' + IST_LABEL : ''}`
}

/** "17 Oct 2026" — the IST calendar date (a date-only value is never shifted). */
export function fmtDate(v, { fallback = '—' } = {}) {
  const p = parse(v)
  if (!p) return v === null || v === undefined || v === '' ? fallback : String(v)
  return dateStr(istParts(p.ms))
}

/** "12:34:58 IST" (opts as fmtDateTime). */
export function fmtTime(v, { seconds = true, label = true, fallback = '—' } = {}) {
  const p = parse(v)
  if (!p || p.dateOnly) return v === null || v === undefined || v === '' ? fallback : String(v)
  return `${timeStr(istParts(p.ms), seconds)}${label ? ' ' + IST_LABEL : ''}`
}

/** "just now" / "5m ago" / "3h ago" / "2d ago"; past the cutoff (days) the date. */
export function fmtAgo(v, { now = Date.now(), fallback = '—', maxDays = 30 } = {}) {
  const p = parse(v)
  if (!p) return v === null || v === undefined || v === '' ? fallback : String(v)
  const sec = Math.round((now - p.ms) / 1000)
  if (sec < 0) return fmtDateTime(p.ms, { seconds: false })
  if (sec < 45) return 'just now'
  if (sec < 3600) return `${Math.max(1, Math.round(sec / 60))}m ago`
  if (sec < 86400) return `${Math.round(sec / 3600)}h ago`
  if (sec < maxDays * 86400) return `${Math.round(sec / 86400)}d ago`
  return fmtDate(p.ms)
}

/** Today's IST date as "YYYY-MM-DD" (for date inputs and file names). */
export function todayIst(now = Date.now()) {
  const t = istParts(now)
  return `${t.y}-${p2(t.mo)}-${p2(t.d)}`
}

/** IST wall time as "YYYY-MM-DD HH:MM:SS" (for file names, logs, CSV). */
export function istStamp(v = Date.now()) {
  const t = istParts(v)
  return t ? `${t.y}-${p2(t.mo)}-${p2(t.d)} ${timeStr(t, true)}` : ''
}
