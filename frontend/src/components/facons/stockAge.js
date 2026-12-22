// FA & CONS stock dates: 20-Nov-2026 style, and how many days old a stock date is (IST)
import { todayIst } from '@/utils/istTime'

const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']
export const fmtDay = (iso) => {
  const m = String(iso || '').slice(0, 10).match(/^(\d{4})-(\d{2})-(\d{2})$/)
  return m ? `${m[3]}-${MONTHS[+m[2] - 1]}-${m[1]}` : '—'
}
export const ageDays = (iso) => {
  if (!iso) return null
  const a = new Date(`${String(iso).slice(0, 10)}T00:00:00`), b = new Date(`${todayIst()}T00:00:00`)
  return Math.round((b - a) / 86400000)
}
export const ageTone = (d) => (d == null ? 'text-gray-400' : d <= 1 ? 'text-green-700' : d <= 7 ? 'text-amber-700' : 'text-red-600')
