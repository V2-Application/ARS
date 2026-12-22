import { useEffect, useState } from 'react'
import { Filter } from 'lucide-react'
import { rlsAPI } from '@/services/api'

// "Your data scope: 152 stores · all products" — shown on pages that limit what they
// list to the signed-in user's store / product scope (Settings › Row-Level Security).
// Renders nothing for users who see everything.
let cached = null

export function useMyScope() {
  const [scope, setScope] = useState(cached)
  useEffect(() => {
    if (cached) return
    rlsAPI.myScope().then(r => { cached = r.data.data; setScope(cached) }).catch(() => {})
  }, [])
  return scope
}

export default function ScopeNote({ className = '' }) {
  const s = useMyScope()
  if (!s || s.unlimited) return null
  const part = (n, total, unit) => (n == null ? `all ${unit}s` : `${n} of ${total} ${unit}s`)
  return (
    <span className={`inline-flex items-center gap-1 text-[11px] px-2 py-0.5 rounded-full bg-sky-50 text-sky-700 border border-sky-200 ${className}`}
          title="Set by an administrator in Settings › Row-Level Security">
      <Filter size={11} /> Your data scope: {part(s.store_count, s.store_total, 'store')} · {part(s.majcat_count, s.majcat_total, 'MAJ_CAT')}
    </span>
  )
}
