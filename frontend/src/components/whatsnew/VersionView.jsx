import { useMemo, useState } from 'react'
import { AlertTriangle, CheckCircle2, ListTodo, MapPin, Pencil, Plus, Search, Share2, Trash2 } from 'lucide-react'
import toast from 'react-hot-toast'
import { releaseNotesAPI } from '@/services/api'
import { confirmDialog } from '@/components/ui/ConfirmDialog'
import FeatureDialog from './FeatureDialog'
import ShareNote from './ShareNote'
import { TYPES, TYPE_STYLE } from './featureTypes'

const hit = (f, q) => !q || [f.title, f.what, f.example, f.where, f.module].some(x => String(x || '').toLowerCase().includes(q))

function Feature({ f, onEdit, onHide }) {
  return (
    <article className="group py-3 border-t border-gray-100 first:border-t-0">
      <div className="flex items-start gap-2.5">
        <span className={`mt-0.5 shrink-0 w-14 text-center rounded border text-[10px] font-bold py-0.5 ${TYPE_STYLE[f.type]}`}>{f.type}</span>
        <div className="min-w-0 flex-1 max-w-3xl">
          <h3 className="text-[14px] font-semibold text-gray-900 leading-snug">{f.title}</h3>
          <p className="text-[13px] text-gray-600 mt-0.5 leading-relaxed">{f.what}</p>
          {f.example && (
            <p className="text-[13px] text-gray-700 mt-1.5 pl-3 border-l-2 border-primary-200 leading-relaxed">
              <span className="font-semibold text-gray-800">Example: </span>{f.example}
            </p>
          )}
          <div className="mt-1.5 flex flex-wrap items-center gap-x-4 gap-y-1 text-[12px]">
            {f.where && <span className="text-gray-500 inline-flex items-center gap-1"><MapPin size={12} /> {f.where}</span>}
            {f.status && <span className="text-amber-800">{f.status}</span>}
          </div>
        </div>
        {onEdit && (
          <div className="shrink-0 flex gap-1 sm:opacity-0 group-hover:opacity-100 focus-within:opacity-100">
            <button onClick={() => onEdit(f)} title="Correct the words" className="p-1 rounded hover:bg-gray-100"><Pencil size={13} className="text-gray-500" /></button>
            <button onClick={() => onHide(f)} title="Take off the page" className="p-1 rounded hover:bg-gray-100"><Trash2 size={13} className="text-gray-500" /></button>
          </div>
        )}
      </div>
    </article>
  )
}

function Check({ c }) {
  const [open, setOpen] = useState(false)
  const ok = c.state === 'ok'
  return (
    <li className="py-2 border-t border-gray-100 first:border-t-0">
      <div className="flex items-start gap-2">
        {ok ? <CheckCircle2 size={15} className="text-emerald-600 mt-0.5 shrink-0" /> : <AlertTriangle size={15} className="text-amber-600 mt-0.5 shrink-0" />}
        <div className="min-w-0 text-[12px]">
          <div className="font-semibold text-gray-800">{c.label}</div>
          <div className="text-gray-600">{c.text}{' '}
            {c.items?.length > 0 && <button onClick={() => setOpen(o => !o)} className="text-primary-600 hover:underline">{open ? 'Hide' : 'Show'}</button>}
          </div>
          {open && <ul className="mt-1 space-y-1 text-gray-600 break-words">{c.items.map((x, i) => <li key={i}>{x}</li>)}</ul>}
        </div>
      </div>
    </li>
  )
}

/** One version: its features by module with search and filters; for super admins the checks and what is still to do. */
export default function VersionView({ title, sub, data, isSuper, onChanged }) {
  const [type, setType] = useState('')
  const [mod, setMod] = useState('')
  const [text, setText] = useState('')
  const [form, setForm] = useState(null)
  const [share, setShare] = useState(false)
  const q = text.trim().toLowerCase()
  const all = data.features
  const canEdit = isSuper && !!data.id

  // each filter counts the rows the other filters leave (Table Standard 5.7)
  const typeCount = (t) => all.filter(f => (!t || f.type === t) && (!mod || f.module === mod) && hit(f, q)).length
  const modules = useMemo(() => {
    const m = new Map()
    all.filter(f => (!type || f.type === type) && hit(f, q)).forEach(f => m.set(f.module, (m.get(f.module) || 0) + 1))
    if (mod && !m.has(mod)) m.set(mod, 0)
    return [...m].sort((a, b) => a[0].localeCompare(b[0]))
  }, [all, type, q, mod])
  const groups = useMemo(() => {
    const m = new Map()
    all.filter(f => (!type || f.type === type) && (!mod || f.module === mod) && hit(f, q))
      .forEach(f => m.set(f.module, [...(m.get(f.module) || []), f]))
    return [...m].sort((a, b) => a[0].localeCompare(b[0])).map(([heading, items]) => ({ heading, items }))
  }, [all, type, mod, q])
  const todo = isSuper ? all.filter(f => f.after) : []
  const side = isSuper && (data.checks?.length > 0 || todo.length > 0)

  const hide = async (f) => {
    const ok = await confirmDialog({ title: 'Take this feature off the page?', body: `"${f.title}" is no longer shown to anybody.`, confirmLabel: 'Take off' })
    if (!ok) return
    try { toast.success((await releaseNotesAPI.hideFeature(f.id)).data.message); onChanged() }
    catch (e) { toast.error(e.response?.data?.detail || 'Not saved') }
  }

  return (
    <div className="flex flex-col xl:flex-row gap-4 items-start">
      <section className="card p-4 flex-1 min-w-0 w-full">
        <div className="flex flex-wrap items-start justify-between gap-2">
          <div>
            <h2 className="text-lg font-bold text-gray-900">{title}</h2>
            <p className="text-[12px] text-gray-500">{sub}</p>
          </div>
          <div className="flex gap-2">
            {canEdit && <button onClick={() => setForm({})} className="btn-secondary btn-sm"><Plus size={14} /> Add a feature</button>}
            <button onClick={() => setShare(true)} disabled={!groups.length} className="btn-secondary btn-sm"><Share2 size={14} /> Share</button>
          </div>
        </div>

        {all.length > 0 && <div className="flex flex-wrap items-center gap-2 mt-3 pb-3 border-b border-gray-200">
          {['', ...TYPES].map(t => (
            <button key={t} onClick={() => setType(t)} aria-pressed={type === t}
              className={`px-2.5 py-1 rounded-full border text-[12px] ${type === t ? 'bg-primary-600 border-primary-600 text-white' : 'border-gray-300 text-gray-700 hover:bg-gray-50'}`}>
              {t || 'All'} {typeCount(t)}
            </button>
          ))}
          <select value={mod} onChange={e => setMod(e.target.value)} aria-label="Module" className="input !w-auto !py-1 text-[12px]">
            <option value="">All modules</option>
            {modules.map(([m, n]) => <option key={m} value={m}>{m} ({n})</option>)}
          </select>
          <label className="relative flex-1 min-w-[160px] max-w-xs">
            <Search size={13} className="absolute left-2.5 top-1/2 -translate-y-1/2 text-gray-400" />
            <input value={text} onChange={e => setText(e.target.value)} placeholder="Search" aria-label="Search features" className="input !py-1 !pl-7 text-[12px]" />
          </label>
        </div>}

        {groups.map(g => (
          <div key={g.heading} className="mt-4">
            <h3 className="text-[13px] font-bold text-primary-700">{g.heading} <span className="font-normal text-gray-400">{g.items.length}</span></h3>
            {g.items.map(f => <Feature key={f.id} f={f} onEdit={canEdit ? setForm : null} onHide={hide} />)}
          </div>
        ))}
        {!groups.length && <p className="py-8 text-center text-sm text-gray-500">{all.length ? 'Nothing fits this search. Clear the filters to see all.' : 'This version brought no change that users can see.'}</p>}
      </section>

      {side && (
        <aside className="w-full xl:w-72 shrink-0 space-y-4">
          {todo.length > 0 && (
            <section className="card p-4">
              <h3 className="text-[13px] font-bold text-gray-900 flex items-center gap-1.5"><ListTodo size={15} className="text-amber-600" /> To do once after the deploy</h3>
              <ul className="mt-1">{todo.map(f => (
                <li key={f.id} className="py-2 text-[12px] text-gray-700 border-t border-gray-100 first:border-t-0">{f.after}<div className="text-gray-500">{f.title}</div></li>
              ))}</ul>
            </section>
          )}
          {data.checks?.length > 0 && (
            <section className="card p-4">
              <h3 className="text-[13px] font-bold text-gray-900">Checks at the first start</h3>
              <ul className="mt-1">{data.checks.map(c => <Check key={c.key} c={c} />)}</ul>
            </section>
          )}
        </aside>
      )}

      {form && <FeatureDialog versionId={data.id} feature={form} modules={[...new Set(all.map(f => f.module))].sort()}
        onClose={() => setForm(null)} onSaved={() => { setForm(null); onChanged() }} />}
      {share && <ShareNote title={`ARS - ${title}`} groups={groups} fileName={`ARS_${title.replace(/\W+/g, '_')}`} onClose={() => setShare(false)} />}
    </div>
  )
}
