import { useCallback, useEffect, useMemo, useState } from 'react'
import { useNavigate, useSearchParams } from 'react-router-dom'
import { ShieldCheck, Send, RotateCcw, Trash2, Lock, Unlock, Download, RefreshCw, PackageCheck, Truck, ClipboardCheck,
  History, Search } from 'lucide-react'
import toast from 'react-hot-toast'
import { bin2binAPI, saveBlob } from '@/services/api'
import useAuthStore from '@/store/authStore'
import { C } from '@/theme/colors'
import { Panel, Banner, Kpi, Btn, Chip, DataTable, Modal, Sub, n, when, errText, ExportPage } from '@/components/sz1/Sz1Ui'
import { BbaHeader, StatusBadge, CheckList, RULE_WORDS, CHANGE_WORDS, fmtPct, inputStyle, Field } from '@/components/bin2bin/BbaUi'

// BIN2BIN ALC — 4 · Approve & Release. A parked session is re-checked against
// live data (LQUA, bin locks, MSA, the grid); approve posts it to Pend ALC
// (SESSION_ID BBA-<id>, SOURCE / ALLOC_MODE BIN2BIN) and locks its bins in one
// transaction; the warehouse gets the transfer list in walking order. Revert
// (before any BDC / DO) and the lock table live here too.
// Spec: docs/BIN2BIN_ALC_BLUEPRINT.md §9, §15.6 → manual/bin2bin_alc.md §J.

const LOCK_STATUSES = ['ACTIVE', 'DISPATCHED', 'RELEASED']

export default function Bin2BinApprovePage() {
  return <ExportPage id="PAGE_BBA_APPROVE"><Bin2BinApprovePageBody /></ExportPage>
}

function Bin2BinApprovePageBody() {
  const nav = useNavigate()
  const [sp, setSp] = useSearchParams()
  const canApprove = useAuthStore(s => s.can('PAGE_BBA_APPROVE', 'APPROVE'))      // ACT_BBA_APPROVE
  const mayExport = useAuthStore(s => s.can('PAGE_BBA_APPROVE', 'EXPORT'))        // transfer list download
  const [q, setQ] = useState(null)
  const [rc, setRc] = useState(null)              // the re-check of the chosen session
  const [checking, setChecking] = useState(false)
  const [leaveOut, setLeaveOut] = useState(false)  // "approve without these bins"
  const [extra, setExtra] = useState('')           // more bins to leave out, pasted
  const [busy, setBusy] = useState(null)
  const [modal, setModal] = useState(null)         // { kind: approve|discard|revert, sid }
  const [note, setNote] = useState('')
  const [lockTick, setLockTick] = useState(0)

  const loadQueue = useCallback(async () => {
    try { const { data: r } = await bin2binAPI.approveQueue(); setQ(r.data) } catch (e) { toast.error(errText(e, 'Queue failed')) }
  }, [])
  useEffect(() => { loadQueue() }, [loadQueue])

  const parked = q?.parked || []
  const id = +sp.get('id') || parked[0]?.SESSION_ID
  const chosen = parked.find(s => s.SESSION_ID === id)

  const excludeList = useMemo(() => {
    const pasted = extra.split(/[\s,;]+/).map(x => x.trim().toUpperCase()).filter(Boolean)
    return [...new Set([...(leaveOut ? rc?.exclude_suggest || [] : []), ...pasted])]
  }, [leaveOut, extra, rc?.exclude_suggest])

  const recheck = useCallback(async (sid, exclude = []) => {
    if (!sid) return
    setChecking(true)
    try { const { data: r } = await bin2binAPI.recheck(sid, exclude); setRc(r.data) }
    catch (e) { setRc(null); toast.error(errText(e, 'Re-check failed')) }
    finally { setChecking(false) }
  }, [])
  // a new session: forget the old answer and choices, re-check from scratch
  useEffect(() => { setRc(null); setLeaveOut(false); setExtra(''); if (chosen) recheck(id) }, [id, !!chosen])   // eslint-disable-line react-hooks/exhaustive-deps

  const download = async (sid, fmt) => {
    try { const res = await bin2binAPI.transferFile(sid, fmt); saveBlob(res, `BIN2BIN_session${sid}_transfer_list.${fmt}`) }
    catch (e) { toast.error(errText(e, 'Transfer list failed')) }
  }
  const act = async () => {
    const { kind, sid } = modal
    setBusy(kind)
    try {
      if (kind === 'approve') {
        const { data: r } = await bin2binAPI.approve(sid, excludeList, note || undefined)
        toast.success(r.message || `Session ${sid} approved`)
        ;(r.data?.warn || []).forEach(w => toast(w, { icon: '⚠️' }))
      } else if (kind === 'discard') {
        await bin2binAPI.discard(sid, note || undefined); toast.success(`Session ${sid} discarded`)
      } else {
        const { data: r } = await bin2binAPI.revert(sid); toast.success(r.message || `Session ${sid} reverted`)
      }
      setModal(null); setNote(''); setRc(null); setSp({})
      loadQueue(); setLockTick(t => t + 1)
    } catch (e) { toast.error(errText(e, `${kind} failed`)) }
    finally { setBusy(null) }
  }

  const t = rc?.totals || {}
  const changedBins = rc?.changed_bins || []
  const lockedBins = rc?.locked_bins || []
  const suggest = rc?.exclude_suggest || []
  const dirty = rc && JSON.stringify([...(rc.excluded || [])].sort()) !== JSON.stringify([...excludeList].sort())

  return (
    <div className="space-y-3" style={{ paddingBottom: 12 }}>
      <BbaHeader scoped current="approve" title="4 · Approve & Release" onRefresh={() => { loadQueue(); setLockTick(x => x + 1); if (chosen) recheck(id, excludeList) }}
        subtitle="Re-check a parked session against live stock, post it to Pend ALC and lock its bins in one transaction, then hand the warehouse its transfer list. Revert is possible until a BDC or DO."
        state={{ approve: q?.approved?.length ? 'done' : undefined }} />

      {q && !q.tables_ready && <Banner tone="blue" label="Not started" text="BIN2BIN ALC has no sessions yet — prepare inputs and run an allocation first." />}
      {!canApprove && <Banner tone="blue" label="View only" text="Approve, revert, discard and lock release need the ACT_BBA_APPROVE permission (Settings › Roles)." />}

      {/* ── waiting for approval ─────────────────────────────────────── */}
      <Panel title="Waiting for approval" icon={ClipboardCheck} collapseKey="bba-ap-queue"
        right={<Chip tone={parked.length ? 'indigo' : 'slate'}>{n(parked.length)} parked</Chip>}
        tip="Stored, complete runs whose balance checks passed. Dry runs and stopped (partial) runs cannot be approved.">
        <DataTable rows={parked.map(s => ({ SESSION_ID: s.SESSION_ID, CREATED: when(s.CREATED_AT), BY: s.CREATED_BY, RULE: RULE_WORDS[s.WAREHOUSE_RULE] || s.WAREHOUSE_RULE,
          BINS: s.BINS_ALIGNED, OF_BINS: s.BINS_TOTAL, UNITS: s.QTY_ALIGNED, EXCESS_PCT: fmtPct(s.EXCESS_PCT), STORES: s.STORES_SERVED,
          AGE_H: Math.round(s.AGE_HRS || 0), CHECKS: s.CHECKS_PASSED ? 'passed' : 'FAILED', NOTE: s.NOTE || '' }))}
          onRow={r => setSp({ id: r.SESSION_ID })} selected={r => r.SESSION_ID === id} maxHeight={240}
          empty="No parked session — run an allocation, then come back." exportName="BIN2BIN_parked_sessions.csv" />
      </Panel>

      {/* ── the chosen session: re-check, release preview, approve ───── */}
      {chosen && (
        <>
          <Panel collapsible={false}>
            <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6, alignItems: 'center' }}>
              <span style={{ fontSize: 15, fontWeight: 800 }}>Session #{id}</span><StatusBadge s={chosen.STATUS} />
              <Chip tone="indigo">{RULE_WORDS[chosen.WAREHOUSE_RULE]}</Chip><Chip>pack #{chosen.PACK_ID}</Chip>
              <Chip>{chosen.CREATED_BY} · {when(chosen.CREATED_AT)}</Chip>
              {rc && <Chip tone={rc.ok ? 'green' : 'red'}>{rc.ok ? 'ready to approve' : `${rc.block.length} blocking`}</Chip>}
              <span style={{ marginLeft: 'auto', display: 'flex', gap: 6, flexWrap: 'wrap' }}>
                <Btn icon={RefreshCw} busy={checking} onClick={() => recheck(id, excludeList)} tip="Run every AP_* check again on live data (read only)">Re-check</Btn>
                {mayExport && <Btn icon={Download} onClick={() => download(id, 'xlsx')} tip="Transfer list workbook — PREVIEW until approved (bins in walking order + article lines)">Transfer list</Btn>}
                <Btn icon={Search} onClick={() => nav(`/bin2bin/sessions?id=${id}`)}>Review</Btn>
                <Btn icon={Trash2} disabled={!canApprove || !!busy} onClick={() => setModal({ kind: 'discard', sid: id })}
                  tip={canApprove ? 'PARKED → DISCARDED. Nothing was posted or locked; the rows stay for audit.' : 'Needs ACT_BBA_APPROVE'}>Discard</Btn>
                <Btn kind="primary" icon={Send} disabled={!canApprove || !rc?.ok || dirty || checking || !!busy}
                  onClick={() => setModal({ kind: 'approve', sid: id })}
                  tip={!canApprove ? 'Needs ACT_BBA_APPROVE' : dirty ? 'Re-check with the bins you left out first' : rc?.ok ? 'Post to Pend ALC and lock the bins — one transaction' : 'A blocking check must be fixed first'}>
                  Approve & release</Btn>
              </span>
            </div>
          </Panel>

          <Panel title={`Re-check #${id}`} icon={ShieldCheck} collapseKey="bba-ap-recheck"
            right={rc && <span>{rc.seconds}s · LQUA {rc.lqua?.now_stamp ? when(rc.lqua.now_stamp) : '—'}{rc.lqua?.same_pull ? ' (the pack’s pull)' : ''}</span>}
            tip="Blocks refuse the approve; warnings and notes do not. AP_BIN_CHANGED compares the latest LQUA with what the session sends, bin by bin.">
            {checking && !rc && <div style={{ fontSize: 12.5, color: C.textSub }}>Checking live data…</div>}
            {rc && <CheckList items={rc.checks} empty="Every check passed — nothing moved since the run" />}
            {suggest.length > 0 && (
              <div style={{ marginTop: 10, border: `1px solid ${C.cardBorder}`, borderRadius: 10, padding: '10px 12px', background: '#fafafa' }}>
                <label style={{ display: 'flex', alignItems: 'center', gap: 8, fontSize: 13, fontWeight: 700, cursor: 'pointer' }}>
                  <input type="checkbox" checked={leaveOut} onChange={e => setLeaveOut(e.target.checked)} />
                  Approve without these {n(suggest.length)} bins
                  <span style={{ fontWeight: 500, color: C.textSub }}>— changed in LQUA or locked by another session; they stay free for the next cycle</span>
                </label>
                {dirty && <div style={{ marginTop: 8 }}><Btn kind="primary" icon={RefreshCw} busy={checking} onClick={() => recheck(id, excludeList)}>Re-check without them</Btn></div>}
              </div>
            )}
            <details style={{ marginTop: 10 }}>
              <summary style={{ fontSize: 12, color: C.textSub, cursor: 'pointer' }}>Leave out other bins…</summary>
              <div style={{ display: 'grid', gap: 6, marginTop: 6, maxWidth: 560 }}>
                <Field label="Bin codes to leave out" tip="Paste bin codes (DH24-A2-0101-B1), separated by spaces, commas or lines. They are neither posted nor locked.">
                  <textarea rows={3} value={extra} onChange={e => setExtra(e.target.value)} style={{ ...inputStyle, fontFamily: 'ui-monospace, Consolas, monospace' }} />
                </Field>
                <div><Btn icon={RefreshCw} busy={checking} disabled={!dirty} onClick={() => recheck(id, excludeList)}>Re-check</Btn></div>
              </div>
            </details>
            {(changedBins.length > 0 || lockedBins.length > 0) && (
              <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(min(420px, 100%), 1fr))', gap: 12, marginTop: 12 }}>
                {changedBins.length > 0 && (
                  <div><Sub tip="SEND = units the session sends (the pack). NOW = units the latest LQUA shows in the bin.">Bins changed in LQUA</Sub>
                    <DataTable rows={changedBins.map(c => ({ BIN: c.BIN, WHAT: CHANGE_WORDS[c.REASON] || c.REASON, SEND: c.PACK_QTY, NOW: c.NOW_QTY, ROWS_DIFFER: c.DIFF_ROWS }))}
                      maxHeight={220} exportName={`BIN2BIN_session${id}_changed_bins.csv`} /></div>
                )}
                {lockedBins.length > 0 && (
                  <div><Sub>Bins locked by another session</Sub>
                    <DataTable rows={lockedBins.map(l => ({ BIN: l.BIN, SESSION: l.SESSION_ID, STORE: l.ST_CD, LOCKED: when(l.LOCKED_AT), UNITS: l.QTY }))}
                      maxHeight={220} exportName={`BIN2BIN_session${id}_locked_bins.csv`} /></div>
                )}
              </div>
            )}
          </Panel>

          {rc && (
            <Panel title="Release preview" icon={PackageCheck} collapseKey="bba-ap-preview"
              tip="What approve writes: Pend ALC rows per bin RDC × store × article, one lock per bin, ALLOC_TYPE from Settings › RELEASE_ALLOC_TYPE.">
              <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(160px, 1fr))', gap: 10 }}>
                <Kpi k="Pend ALC rows" tone="indigo" v={n(t.pend_rows)} x={`session ${rc.pend_session_id} · ${rc.alloc_type}`} />
                <Kpi k="Units posted" v={n(t.pend_units)} x={t.no_article_units ? `${n(t.no_article_units)} more move without an article` : 'every unit has an article'} />
                <Kpi k="Bins to lock" tone="green" v={n(t.bins)} x={`${n(t.stores)} stores · ${n(t.articles)} articles`} />
                <Kpi k="Bins left out" tone={t.excluded_bins ? 'amber' : 'slate'} v={n(t.excluded_bins)} x={t.excluded_bins ? `${n(t.excluded_units)} units stay in the warehouse` : 'none'} />
              </div>
              <div style={{ marginTop: 12 }}>
                <Sub>Per store</Sub>
                <DataTable rows={(rc.by_store || []).map(s => ({ ST_CD: s.ST_CD, ST_NM: s.ST_NM, RDC: s.ST_RDC, BINS: s.BINS, UNITS: s.UNITS, POSTED: s.PEND_UNITS, ARTICLES: s.ARTICLES }))}
                  maxHeight={260} exportName={`BIN2BIN_session${id}_release_by_store.csv`} />
              </div>
            </Panel>
          )}
        </>
      )}

      <ApprovedPanel rows={q?.approved || []} canApprove={canApprove} busy={busy} onRevert={sid => setModal({ kind: 'revert', sid })} onDownload={mayExport ? download : null} />
      <LocksPanel canApprove={canApprove} mayExport={mayExport} tick={lockTick} onChanged={() => { loadQueue(); setLockTick(x => x + 1) }} />

      <Modal open={!!modal} onClose={() => !busy && setModal(null)} width={560} icon={modal?.kind === 'approve' ? Send : modal?.kind === 'revert' ? RotateCcw : Trash2}
        title={modal ? { approve: `Approve session ${modal.sid}?`, discard: `Discard session ${modal.sid}?`, revert: `Revert session ${modal.sid}?` }[modal.kind] : ''}
        footer={<><Btn onClick={() => setModal(null)} disabled={!!busy}>Cancel</Btn>
          <Btn kind="primary" busy={!!busy} onClick={act} icon={modal?.kind === 'approve' ? Send : modal?.kind === 'revert' ? RotateCcw : Trash2}>
            {modal ? { approve: 'Approve & release', discard: 'Discard', revert: 'Revert' }[modal.kind] : ''}</Btn></>}>
        {modal?.kind === 'approve' && (
          <div style={{ display: 'grid', gap: 10, fontSize: 13, lineHeight: 1.6 }}>
            <div>In one transaction: <b>{n(t.pend_rows)}</b> Pend ALC rows ({n(t.pend_units)} units, {rc?.alloc_type}) as session <b>{rc?.pend_session_id}</b>,
              MSA and the grid updated at once, <b>{n(t.bins)}</b> bins locked, the session marked Approved. Any failure saves nothing.</div>
            {t.excluded_bins > 0 && <Banner tone="amber" label="Left out" text={`${n(t.excluded_bins)} bins (${n(t.excluded_units)} units) are neither posted nor locked.`} />}
            {(rc?.warn || []).map(w => <Banner key={w} tone="amber" label="Warning" text={w} />)}
            <Field label="Note (optional)"><input value={note} onChange={e => setNote(e.target.value)} style={inputStyle} maxLength={400} /></Field>
          </div>
        )}
        {modal?.kind === 'discard' && (
          <div style={{ display: 'grid', gap: 10, fontSize: 13, lineHeight: 1.6 }}>
            <div>The session becomes DISCARDED: it can no longer be approved. Its rows stay for audit; nothing was posted or locked.</div>
            <Field label="Why (optional)"><input value={note} onChange={e => setNote(e.target.value)} style={inputStyle} maxLength={400} /></Field>
          </div>
        )}
        {modal?.kind === 'revert' && (
          <div style={{ fontSize: 13, lineHeight: 1.6 }}>Through Pend ALC: the session’s rows are deleted, MSA and the grid get the units back, its active bin
            locks are released and the session is parked again. Refused once any row has a BDC or DO, or a bin was dispatched.</div>
        )}
      </Modal>
    </div>
  )
}

function ApprovedPanel({ rows, canApprove, busy, onRevert, onDownload }) {
  return (
    <Panel title="Approved" icon={History} collapseKey="bba-ap-approved" right={<Chip tone="green">{n(rows.length)} sessions</Chip>}
      tip="Approved sessions, how far Pend ALC has taken them (BDC / DO) and their bin locks. Revert only before any BDC or DO.">
      {!rows.length ? <div style={{ fontSize: 12, color: C.textMuted }}>No session approved yet.</div> : (
        <div style={{ display: 'grid', gap: 8 }}>
          {rows.map(a => {
            const p = a.pend || {}
            const lk = a.locks || {}
            return (
              <div key={a.SESSION_ID} style={{ display: 'flex', flexWrap: 'wrap', gap: 8, alignItems: 'center', border: `1px solid ${C.cardBorder}`,
                                               borderRadius: 10, padding: '8px 12px' }}>
                <b>#{a.SESSION_ID}</b><Chip tone="green">{a.PEND_SESSION_ID}</Chip>
                <span style={{ fontSize: 12, color: C.textSub }}>{a.APPROVED_BY} · {when(a.APPROVED_AT)}</span>
                <Chip>{n(p.rows)} rows · {n(p.alloc_qty)} units</Chip>
                <Chip tone={p.bdc_qty ? 'amber' : 'slate'}>BDC {n(p.bdc_qty)}</Chip>
                <Chip tone={p.do_qty ? 'amber' : 'slate'}>DO {n(p.do_qty)}</Chip>
                <Chip tone="indigo"><Lock size={11} style={{ verticalAlign: -1 }} /> {n(lk.ACTIVE || 0)} active</Chip>
                {lk.DISPATCHED ? <Chip tone="green"><Truck size={11} style={{ verticalAlign: -1 }} /> {n(lk.DISPATCHED)} dispatched</Chip> : null}
                {a.EXCLUDED_BINS ? <Chip tone="amber">{n(a.EXCLUDED_BINS)} bins left out</Chip> : null}
                <span style={{ marginLeft: 'auto', display: 'flex', gap: 6 }}>
                  {onDownload && <>
                    <Btn icon={Download} onClick={() => onDownload(a.SESSION_ID, 'xlsx')} tip="Transfer list workbook (bins in walking order + article lines)">Transfer list</Btn>
                    <Btn icon={Download} onClick={() => onDownload(a.SESSION_ID, 'csv')} tip="Bin-level transfer list as CSV">CSV</Btn>
                  </>}
                  <Btn icon={RotateCcw} disabled={!canApprove || !a.can_revert || !!busy} onClick={() => onRevert(a.SESSION_ID)}
                    tip={!canApprove ? 'Needs ACT_BBA_APPROVE' : a.can_revert ? 'Take it back out of Pend ALC, release its locks, park it again'
                      : 'A BDC or DO touched its rows, or a bin was dispatched — it can no longer be reverted'}>Revert</Btn>
                </span>
              </div>
            )
          })}
        </div>
      )}
    </Panel>
  )
}

function LocksPanel({ canApprove, mayExport, tick, onChanged }) {
  const [status, setStatus] = useState('ACTIVE')
  const [search, setSearch] = useState('')
  const [data, setData] = useState(null)
  const [rel, setRel] = useState(null)        // the lock being released
  const [reason, setReason] = useState('')
  const [busy, setBusy] = useState(false)

  const load = useCallback(async () => {
    try { const { data: r } = await bin2binAPI.locks({ status: status || undefined, search: search || undefined, top: 3000 }); setData(r.data) }
    catch (e) { toast.error(errText(e, 'Locks failed')) }
  }, [status, search])
  useEffect(() => { load() }, [load, tick])

  const release = async () => {
    setBusy(true)
    try {
      const { data: r } = await bin2binAPI.releaseLock(rel.LOCK_ID, reason)
      toast.success(r.message || 'Lock released')
      if (r.data?.warn) toast(r.data.warn, { icon: '⚠️', duration: 9000 })
      setRel(null); setReason(''); onChanged()
    } catch (e) { toast.error(errText(e, 'Release failed')) }
    finally { setBusy(false) }
  }
  // the bin's articles as a ready Pend ALC › Adhoc Close upload, session BBA-<id> filled (read only)
  const adhocFile = async (lk) => {
    try {
      const res = await bin2binAPI.lockAdhocFile(lk.LOCK_ID)
      saveBlob(res, `AdhocClose_BIN2BIN_${lk.SESSION_ID}_${lk.ST_CD}.xlsx`)
      toast.success('Adhoc Close file downloaded — upload it in Pend ALC › Adhoc Close if the bin is not going')
    } catch (e) { toast.error(errText(e, 'Adhoc Close file failed')) }
  }
  const auto = async () => {
    setBusy(true)
    try { const { data: r } = await bin2binAPI.autoRelease(); toast.success(r.message || 'Checked'); onChanged() }
    catch (e) { toast.error(errText(e, 'Auto-release failed')) }
    finally { setBusy(false) }
  }
  const c = data?.counts || {}
  return (
    <Panel title="Bin locks" icon={Lock} collapseKey="bba-ap-locks"
      tip="A bin approved to a store is locked: no new inventory build takes it. DISPATCHED = a newer LQUA shows it empty (checked on every LQUA inventory build). RELEASED = by hand or by a revert."
      right={<>
        {LOCK_STATUSES.map(s => <Chip key={s} tone={s === 'ACTIVE' ? 'indigo' : s === 'DISPATCHED' ? 'green' : 'slate'}>{s.toLowerCase()} {n(c[s]?.BINS || 0)}</Chip>)}
        <Btn icon={Truck} busy={busy} disabled={!canApprove} onClick={auto} tip={canApprove ? 'Mark DISPATCHED every locked bin the latest LQUA shows empty' : 'Needs ACT_BBA_APPROVE'}>Check LQUA</Btn>
      </>}>
      <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', marginBottom: 8 }}>
        <select value={status} onChange={e => setStatus(e.target.value)} style={{ ...inputStyle, width: 'auto' }}>
          <option value="">every status</option>{LOCK_STATUSES.map(s => <option key={s} value={s}>{s}</option>)}
        </select>
        <input value={search} onChange={e => setSearch(e.target.value)} placeholder="bin, store or reason" style={{ ...inputStyle, width: 220 }} />
      </div>
      <DataTable rows={(data?.rows || []).map(l => ({ LOCK_ID: l.LOCK_ID, BIN: l.BIN, RDC: l.BIN_RDC, SESSION_ID: l.SESSION_ID, ST_CD: l.ST_CD,
        UNITS: l.QTY_AT_LOCK, STATUS: l.STATUS, LOCKED: when(l.LOCKED_AT), BY: l.LOCKED_BY, AGE_H: Math.round(l.AGE_HRS || 0),
        RELEASED: when(l.RELEASED_AT), RELEASED_BY: l.RELEASED_BY || '', REASON: l.RELEASE_REASON || '' }))}
        onRow={r => (canApprove && r.STATUS === 'ACTIVE' ? setRel(r) : null)} maxHeight={360} exportName="BIN2BIN_bin_locks.csv"
        empty={status ? `No ${status.toLowerCase()} lock.` : 'No lock yet.'} />
      {data && <div style={{ fontSize: 11.5, color: C.textMuted, marginTop: 6 }}>{n(data.total)} locks{data.total > (data.rows || []).length ? ` · first ${n(data.rows.length)} shown` : ''}
        {canApprove ? ' · click an active lock to release it' : ''}</div>}
      <Modal open={!!rel} onClose={() => !busy && setRel(null)} title={rel ? `Release the lock on ${rel.BIN}?` : ''} icon={Unlock} width={520}
        footer={<>{mayExport && <Btn icon={Download} onClick={() => adhocFile(rel)} disabled={busy}
                       tip={`The bin's articles for ${rel?.ST_CD} as a ready Pend ALC › Adhoc Close upload: session BBA-${rel?.SESSION_ID}, QTY = the bin's units`}>Adhoc Close file</Btn>}
                  <Btn onClick={() => setRel(null)} disabled={busy}>Keep it</Btn><Btn kind="primary" icon={Unlock} busy={busy} disabled={reason.trim().length < 3} onClick={release}>Release</Btn></>}>
        {rel && (
          <div style={{ display: 'grid', gap: 10, fontSize: 13, lineHeight: 1.6 }}>
            <div>Session {rel.SESSION_ID} sent this bin ({n(rel.UNITS)} units) to {rel.ST_CD}. Once released, the next inventory build can take it again.
              The session’s Pend ALC rows are <b>not</b> changed — if the bin is not going, take the <b>Adhoc Close file</b> (session BBA-{rel.SESSION_ID},
              the bin's units per article) and upload it in Pend ALC › Adhoc Close.</div>
            <Field label="Why"><input autoFocus value={reason} onChange={e => setReason(e.target.value)} style={inputStyle} maxLength={200}
              placeholder="e.g. bin damaged, stock re-binned, transfer cancelled" /></Field>
          </div>
        )}
      </Modal>
    </Panel>
  )
}
