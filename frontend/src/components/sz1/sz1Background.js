import { sz1API } from '@/services/api'

// Long 1SZ requests run as background calls (2026-11-11). arsv3 sits behind
// Cloudflare, which ends any request after 100 s while the server keeps
// working — the page showed an error and a retry started a second copy of the
// same SQL. Now the start request (?background=true) answers at once with a
// call id and the page polls GET /sz1/calls/{id}; every poll answers in
// milliseconds. Pressing the button again with the same body joins the
// running call instead of starting a second one.

const aborted = () => new DOMException('Stopped waiting', 'AbortError')

const wait = (ms, signal) => new Promise((resolve, reject) => {
  if (signal?.aborted) { reject(aborted()); return }
  const t = setTimeout(resolve, ms)
  signal?.addEventListener('abort', () => { clearTimeout(t); reject(aborted()) }, { once: true })
})

/**
 * start: () => the axios call that starts the work (answers {data: {call}}).
 * Resolves with the call's result; rejects with its message (errText reads e.message).
 * onTick(call) gets every poll ({state, seconds}); signal stops the waiting, not the server work.
 */
export async function inBackground(start, { signal, onTick } = {}) {
  const { data: r } = await start()
  let c = r?.data?.call
  if (!c) return r?.data                       // a server without background calls answered directly
  onTick?.(c)
  let misses = 0
  while (c.state === 'running') {
    await wait(c.seconds < 10 ? 1000 : 2000, signal)
    try {
      const { data: p } = await sz1API.call(c.id, signal)
      c = p.data; misses = 0
      onTick?.(c)
    } catch (e) {
      // 404 = the server lost it (restart / expired): say so. A dropped poll is retried a few times.
      // 503 = ARS is busy: it answers, so the work goes on.
      misses += e?.response?.status === 503 ? 0.2 : 1
      if (signal?.aborted || e?.response?.status === 404 || misses >= 4) throw e
    }
  }
  if (c.state === 'failed') {
    const e = new Error(c.error || 'The request failed')
    e.status = c.status
    throw e
  }
  return c.result
}
