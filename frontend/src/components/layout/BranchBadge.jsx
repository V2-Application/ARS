import clsx from 'clsx'
import useBuildInfo from '@/hooks/useBuildInfo'

// Tailwind needs literal class names, so each tone lists them in full.
const TONES = {
  dark: {
    main: 'bg-emerald-900 text-emerald-200',
    dev: 'bg-amber-900 text-amber-200',
    feature: 'bg-blue-900 text-blue-200',
    unknown: 'bg-gray-700 text-gray-300',
    mismatch: 'bg-red-900 text-red-200',
  },
  light: {
    main: 'bg-emerald-100 text-emerald-800',
    dev: 'bg-amber-100 text-amber-800',
    feature: 'bg-blue-100 text-blue-800',
    unknown: 'bg-gray-200 text-gray-600',
    mismatch: 'bg-red-100 text-red-800',
  },
}

// Branch pill: MAIN / DEV / <feature branch>, or "DEV / MAIN" in red when the
// frontend and backend run different branches. `short` = collapsed sidebar.
// `surface` picks colours for the dark sidebar or light footer.
export default function BranchBadge({ surface = 'dark', short = false, className }) {
  const { tone, label, shortLabel, mismatch, tooltip } = useBuildInfo()
  return (
    <span
      title={tooltip}
      className={clsx(
        'inline-block rounded-full font-bold tracking-wider leading-none cursor-default select-none whitespace-nowrap',
        short ? 'px-1.5 py-[3px] text-[9px]' : 'px-1.5 py-[2px] text-[8px]',
        TONES[surface][tone],
        className
      )}
    >
      {mismatch && !short && '⚠ '}{short ? shortLabel : label}
    </span>
  )
}
