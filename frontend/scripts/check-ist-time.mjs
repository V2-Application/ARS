// Quick check for src/utils/istTime.js — run: node scripts/check-ist-time.mjs
// It must pass in any machine time zone, e.g. TZ=America/Los_Angeles node ...
import assert from 'node:assert/strict'
import {
  toDate, istParts, fmtDateTime, fmtDate, fmtTime, fmtAgo, todayIst, istStamp,
} from '../src/utils/istTime.js'

const cases = [
  // SAP run 402: stored UTC 07:04:58, the API zones it — both forms read 12:34:58 IST.
  ['2026-10-17T07:04:58.617000+00:00', '17 Oct 2026, 12:34:58 IST'],
  ['2026-10-17T07:04:58Z', '17 Oct 2026, 12:34:58 IST'],
  ['2026-10-17 07:04:58+0000', '17 Oct 2026, 12:34:58 IST'],
  ['2026-10-17T12:34:58.617+05:30', '17 Oct 2026, 12:34:58 IST'],
  // Snowflake LAST_ALTERED carries -07:00.
  ['2026-10-16T12:33:10.123-07:00', '17 Oct 2026, 01:03:10 IST'],
  // Naive = already IST (SYSDATETIME / datetime.now()) — never shifted.
  ['2026-10-17 12:34:58', '17 Oct 2026, 12:34:58 IST'],
  ['2026-10-17T12:34:58.6170000', '17 Oct 2026, 12:34:58 IST'],
  ['2026-10-17T23:59', '17 Oct 2026, 23:59:00 IST'],
  // Date-only business dates are never shifted.
  ['2026-10-17', '17 Oct 2026'],
  // UTC late evening crosses into the next IST day.
  ['2026-10-16T19:35:49+00:00', '17 Oct 2026, 01:05:49 IST'],
  // RFC 2822 (what Python's email.utils / some proxies return).
  ['Sat, 17 Oct 2026 07:04:58 GMT', '17 Oct 2026, 12:34:58 IST'],
]
for (const [input, want] of cases) assert.equal(fmtDateTime(input), want, input)

assert.equal(fmtDateTime(null), '—')
assert.equal(fmtDateTime(''), '—')
assert.equal(fmtDateTime(undefined, { fallback: '' }), '')
assert.equal(fmtDateTime('not a date'), 'not a date')
assert.equal(fmtDateTime('2026-10-17T07:04:58Z', { seconds: false }), '17 Oct 2026, 12:34 IST')
assert.equal(fmtDateTime('2026-10-17T07:04:58Z', { label: false }), '17 Oct 2026, 12:34:58')
assert.equal(fmtDate('2026-10-16T19:35:49Z'), '17 Oct 2026')
assert.equal(fmtDate('2026-10-17'), '17 Oct 2026')
assert.equal(fmtTime('2026-10-17T07:04:58Z'), '12:34:58 IST')
assert.equal(fmtTime('2026-10-17 12:34:58', { seconds: false, label: false }), '12:34')

// Date objects and epoch numbers are instants.
const inst = Date.UTC(2026, 9, 17, 7, 4, 58)
assert.equal(fmtDateTime(new Date(inst)), '17 Oct 2026, 12:34:58 IST')
assert.equal(fmtDateTime(inst), '17 Oct 2026, 12:34:58 IST')
assert.equal(toDate('2026-10-17 12:34:58').getTime(), inst)
assert.deepEqual(istParts('2026-10-17T07:04:58Z'), { y: 2026, mo: 10, d: 17, h: 12, mi: 34, s: 58 })

// Relative times.
const now = Date.UTC(2026, 9, 17, 9, 0, 0) // 14:30 IST
assert.equal(fmtAgo('2026-10-17T08:59:30Z', { now }), 'just now')
assert.equal(fmtAgo('2026-10-17 14:20:00', { now }), '10m ago')
assert.equal(fmtAgo('2026-10-17T07:04:58Z', { now }), '2h ago')
assert.equal(fmtAgo('2026-10-15 14:30:00', { now }), '2d ago')

assert.equal(todayIst(Date.UTC(2026, 9, 16, 19, 0, 0)), '2026-10-17') // 00:30 IST next day
assert.equal(istStamp('2026-10-17T07:04:58Z'), '2026-10-17 12:34:58')

console.log(`istTime ok (${cases.length} cases + extras), machine TZ=${Intl.DateTimeFormat().resolvedOptions().timeZone}`)
