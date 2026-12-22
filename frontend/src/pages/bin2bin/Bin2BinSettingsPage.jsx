import { useCallback, useEffect, useMemo, useState } from 'react'
import { Settings2, Save, RotateCcw, Wrench } from 'lucide-react'
import toast from 'react-hot-toast'
import { bin2binAPI } from '@/services/api'
import useAuthStore from '@/store/authStore'
import { C } from '@/theme/colors'
import { Panel, Banner, Btn, Chip, errText } from '@/components/sz1/Sz1Ui'
import { BbaHeader, inputStyle, Toggle } from '@/components/bin2bin/BbaUi'

// BIN2BIN ALC — Settings: defaults for new runs and for the input builders.
// Save validates every value first and writes nothing if any is bad. The
// warehouse rule is not here: every run chooses it. Spec: blueprint §5.

const GROUP_HELP = {
  Strategy: 'How bins find stores. Every run can change these on the Run page.',
  Threshold: 'Eligibility % = units of the bin the store needs ÷ all units in the bin.',
  Order: 'Who goes first, and how a tie is broken.',
  Guards: 'Optional caps so one store cannot take everything, or too much it does not need.',
  Log: 'What the eligibility log keeps for “Why?”.',
  Inputs: 'Defaults for building the bin inventory and the requirement.',
  Release: 'Used when sessions are approved into Pending Allocation.',
}

export default function Bin2BinSettingsPage() {
  const mayEdit = useAuthStore(s => s.can('PAGE_BBA_SETTINGS', 'EDIT'))
  const [d, setD] = useState(null)
  const [vals, setVals] = useState({})
  const [busy, setBusy] = useState(false)
  const load = useCallback(async () => {
    try { const { data: r } = await bin2binAPI.settings(); setD(r.data); setVals(r.data.values) } catch (e) { toast.error(errText(e, 'Settings failed')) }
  }, [])
  useEffect(() => { load() }, [load])
  const groups = useMemo(() => {
    const g = {}
    ;(d?.items || []).forEach(i => { (g[i.group] = g[i.group] || []).push(i) })
    return g
  }, [d])
  const changed = d ? Object.keys(vals).filter(k => String(vals[k]) !== String(d.values[k])) : []

  const save = async () => {
    setBusy(true)
    try { await bin2binAPI.saveSettings(Object.fromEntries(changed.map(k => [k, vals[k]]))); toast.success('Saved'); load() }
    catch (e) { toast.error(errText(e, 'Not saved')) } finally { setBusy(false) }
  }
  const reset = async () => {
    setBusy(true)
    try { await bin2binAPI.resetSettings(); toast.success('Back to defaults'); load() } catch (e) { toast.error(errText(e, 'Reset failed')) } finally { setBusy(false) }
  }
  const repair = async () => {
    setBusy(true)
    try { const { data: r } = await bin2binAPI.repairTables(); r.success ? toast.success(r.message) : toast.error(r.message) }
    catch (e) { toast.error(errText(e, 'Repair failed')) } finally { setBusy(false) }
  }

  return (
    <div className="space-y-3" style={{ paddingBottom: 12 }}>
      <BbaHeader current="settings" title="Settings" onRefresh={load}
        subtitle="Defaults for new runs and the input builders. Each session stores the values it used, so a change never alters an earlier session."
        extra={!mayEdit ? <Chip>View only — saving needs Edit on this page (Settings → Roles)</Chip> : <>
          <Btn icon={Wrench} busy={busy} onClick={repair} tip="Re-run 042_bba_module.sql — creates only missing tables (and the shared VW_MASTER_STORE view if missing), never drops">Repair tables</Btn>
          <Btn icon={RotateCcw} disabled={busy} onClick={reset}>Reset to defaults</Btn>
          <Btn kind="primary" icon={Save} busy={busy} disabled={!changed.length} onClick={save}>Save{changed.length ? ` (${changed.length})` : ''}</Btn>
        </>} />
      <Banner tone="blue" label="Warehouse rule" text="Not a setting: every run must choose Own RDC only, Own RDC first or All RDCs on the Run page." />
      {Object.entries(groups).map(([g, items]) => (
        <Panel key={g} title={g} icon={Settings2} tip={GROUP_HELP[g]} collapseKey={`bba-set-${g}`}>
          <div style={{ display: 'grid', gap: 8 }}>
            {items.map(i => (
              <div key={i.key} style={{ display: 'grid', gridTemplateColumns: 'minmax(220px, 1.3fr) minmax(160px, 1fr) auto', gap: 10, alignItems: 'center',
                                        borderBottom: `1px solid #f1f5f9`, paddingBottom: 8 }}>
                <div>
                  <div style={{ fontSize: 12.5, fontWeight: 700 }}>{i.label}</div>
                  <div style={{ fontSize: 11, color: C.textMuted, fontFamily: 'ui-monospace, Consolas, monospace' }}>{i.key} · default {String(i.default)}</div>
                </div>
                <Input item={i} v={vals[i.key]} on={v => setVals(x => ({ ...x, [i.key]: v }))} />
                <Chip tone={String(vals[i.key]) !== String(d.values[i.key]) ? 'amber' : i.source === 'USER' ? 'indigo' : 'slate'}>
                  {String(vals[i.key]) !== String(d.values[i.key]) ? 'changed' : i.source}
                </Chip>
              </div>
            ))}
          </div>
        </Panel>
      ))}
    </div>
  )
}

function Input({ item, v, on }) {
  if (item.kind === 'choice') return <select style={inputStyle} value={v} onChange={e => on(e.target.value)}>{item.choices.map(c => <option key={c}>{c}</option>)}</select>
  if (item.kind === 'bool') return <Toggle on={+v === 1} onChange={x => on(x ? 1 : 0)} label={+v === 1 ? 'On' : 'Off'} />
  if (item.kind === 'num' || item.kind === 'int') return <input type="number" style={inputStyle} value={v} min={item.min} max={item.max} onChange={e => on(e.target.value)} />
  return <input style={inputStyle} value={v} onChange={e => on(e.target.value)} />
}
