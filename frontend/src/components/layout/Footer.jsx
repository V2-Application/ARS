import { Link } from 'react-router-dom'
import BranchBadge from './BranchBadge'
import NewMark from './NewMark'
import useBuildInfo from '@/hooks/useBuildInfo'
import { todayIst } from '@/utils/istTime'

export default function Footer() {
  const { version } = useBuildInfo()
  return (
    // One line at every width: phones keep the version and credit only
    <div className="flex items-center justify-center gap-2 sm:gap-3 py-1.5 sm:py-2 px-2 border-t border-gray-200 bg-gray-50/80 text-[8px] text-gray-400 select-none shrink-0 whitespace-nowrap overflow-hidden">
      <span className="flex items-center gap-1.5">
        <Link to="/release-notes" title="What's new in this version" className="font-bold text-gray-500 hover:text-primary-600 hover:underline inline-flex items-center gap-1">
          ARS {version}<NewMark />
        </Link>
        <BranchBadge surface="light" />
      </span>
      <span className="hidden md:inline text-gray-300">|</span>
      <span className="hidden md:inline">Auto Replenishment System</span>
      <span className="text-gray-300">|</span>
      <span>Designed & Developed by <span className="font-semibold text-gray-500">Santosh Kumar</span></span>
      <span className="hidden sm:inline text-gray-300">|</span>
      <span className="hidden sm:inline">&copy; {todayIst().slice(0, 4)} All rights reserved</span>
    </div>
  )
}
