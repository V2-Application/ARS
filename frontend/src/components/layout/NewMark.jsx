import useWhatsNew from '@/hooks/useWhatsNew'

/** "New" next to the version until the user has opened What's New. */
export default function NewMark() {
  const { isNew } = useWhatsNew()
  if (!isNew) return null
  return <span className="px-1 py-[2px] rounded bg-emerald-600 text-white text-[8px] font-bold leading-none normal-case tracking-normal">New</span>
}
