import { useState } from 'react'
import toast from 'react-hot-toast'
import { releaseNotesAPI } from '@/services/api'
import Dialog from './Dialog'
import { TYPES } from './featureTypes'

const FIELDS = [
  ['title', 'Title', 1, 'Short, in simple words', true],
  ['what', 'What changed', 3, 'What is different now for the user', true],
  ['example', 'Example', 2, 'One example from daily work, with numbers'],
  ['where', 'Where', 1, 'Menu › Page'],
  ['status', 'Status', 1, 'Only when it is not on for everybody yet, e.g. "Off until switched on in Settings"'],
  ['after', 'To do once after the deploy', 2, 'Only super admins see this'],
]

/** Add a feature to a version or correct its words (super admin). */
export default function FeatureDialog({ versionId, feature, modules, onClose, onSaved }) {
  const [f, setF] = useState({ type: 'New', module: '', title: '', what: '', example: '', where: '', status: '', after: '', ...feature })
  const [busy, setBusy] = useState(false)
  const set = (k) => (e) => setF(x => ({ ...x, [k]: e.target.value }))
  const ready = f.module.trim() && f.title.trim() && f.what.trim()

  const save = async () => {
    setBusy(true)
    try {
      const body = Object.fromEntries(['type', 'module', ...FIELDS.map(x => x[0])].map(k => [k, f[k] || '']))
      const r = feature?.id ? await releaseNotesAPI.updateFeature(feature.id, body) : await releaseNotesAPI.addFeature(versionId, body)
      toast.success(r.data.message)
      onSaved()
    } catch (e) { toast.error(e.response?.data?.detail || 'Not saved'); setBusy(false) }
  }

  return (
    <Dialog title={feature?.id ? 'Correct this feature' : 'Add a feature'} onClose={onClose}
      foot={<>
        <button onClick={onClose} className="btn-secondary btn-sm">Cancel</button>
        <button onClick={save} disabled={busy || !ready} className="btn-primary btn-sm">{busy ? 'Saving…' : 'Save'}</button>
      </>}>
      <div className="space-y-3">
        <div className="flex gap-3">
          <label className="block w-32"><span className="label">Type</span>
            <select value={f.type} onChange={set('type')} className="input">{TYPES.map(t => <option key={t}>{t}</option>)}</select></label>
          <label className="block flex-1"><span className="label">Module *</span>
            <input list="wn-modules" value={f.module} onChange={set('module')} maxLength={80} className="input" />
            <datalist id="wn-modules">{modules.map(m => <option key={m} value={m} />)}</datalist></label>
        </div>
        {FIELDS.map(([k, label, rows, hint, must]) => (
          <label key={k} className="block"><span className="label">{label}{must ? ' *' : ''}</span>
            {rows > 1
              ? <textarea value={f[k] || ''} onChange={set(k)} rows={rows} placeholder={hint} className="input" />
              : <input value={f[k] || ''} onChange={set(k)} placeholder={hint} className="input" />}
          </label>
        ))}
      </div>
    </Dialog>
  )
}
