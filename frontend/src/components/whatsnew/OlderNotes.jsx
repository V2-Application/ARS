import { useEffect, useMemo, useState } from 'react'
import { Share2, Trash2 } from 'lucide-react'
import toast from 'react-hot-toast'
import { releaseNotesAPI } from '@/services/api'
import { confirmDialog } from '@/components/ui/ConfirmDialog'
import { fmtDate } from '@/utils/istTime'
import ShareNote from './ShareNote'

/** The daily notes from before the versions (until 24 Jul 2026), newest day first. */
export default function OlderNotes({ isSuper }) {
  const [items, setItems] = useState(null)
  const [share, setShare] = useState(false)
  const load = () => releaseNotesAPI.list({ limit: 3000 })
    .then(r => setItems(r.data.data?.items || []))
    .catch(e => { setItems([]); toast.error(e.response?.data?.detail || 'The older notes could not be read') })
  useEffect(() => { load() }, [])
  const groups = useMemo(() => {
    const m = new Map()
    ;(items || []).forEach(e => m.set(e.note_date, [...(m.get(e.note_date) || []), e]))
    return [...m].sort((a, b) => (a[0] < b[0] ? 1 : -1))
      .map(([d, list]) => ({ heading: fmtDate(d), items: list.map(e => ({ ...e, what: String(e.detail || '').replace(/\*\*/g, '') })) }))
  }, [items])
  const remove = async (e) => {
    const ok = await confirmDialog({ title: 'Delete this note?', body: `"${e.title}" is deleted for everybody.`, confirmLabel: 'Delete' })
    if (!ok) return
    try { await releaseNotesAPI.remove(e.id); toast.success('Note deleted'); load() }
    catch (err) { toast.error(err.response?.data?.detail || 'Not deleted') }
  }
  return (
    <section className="card p-4">
      <div className="flex items-start justify-between gap-2">
        <div>
          <h2 className="text-lg font-bold text-gray-900">Older notes</h2>
          <p className="text-[12px] text-gray-500">Day by day, from before ARS kept versions.</p>
        </div>
        <button onClick={() => setShare(true)} disabled={!groups.length} className="btn-secondary btn-sm"><Share2 size={14} /> Share</button>
      </div>
      {items === null && <p className="py-8 text-center text-sm text-gray-500">Loading…</p>}
      {items && !items.length && <p className="py-8 text-center text-sm text-gray-500">There are no older notes.</p>}
      {groups.map(g => (
        <div key={g.heading} className="mt-4">
          <h3 className="text-[13px] font-bold text-primary-700">{g.heading}</h3>
          {g.items.map(e => (
            <article key={e.id} className="group py-3 border-t border-gray-100 first:border-t-0 flex items-start gap-3">
              <div className="min-w-0 flex-1 max-w-3xl">
                <h4 className="text-[14px] font-semibold text-gray-900">{e.title}</h4>
                {e.what && <p className="text-[13px] text-gray-600 mt-0.5 leading-relaxed">{e.what}</p>}
                {e.example && <p className="text-[13px] text-gray-700 mt-1.5 pl-3 border-l-2 border-primary-200"><span className="font-semibold">Example: </span>{e.example}</p>}
                <p className="text-[12px] text-gray-500 mt-1">{e.area}</p>
              </div>
              {isSuper && <button onClick={() => remove(e)} title="Delete" className="p-1 rounded hover:bg-gray-100 sm:opacity-0 group-hover:opacity-100 focus:opacity-100"><Trash2 size={13} className="text-gray-500" /></button>}
            </article>
          ))}
        </div>
      ))}
      {share && <ShareNote title="ARS - older notes" groups={groups} fileName="ARS_older_notes" onClose={() => setShare(false)} />}
    </section>
  )
}
