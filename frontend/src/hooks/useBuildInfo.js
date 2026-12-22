import { useEffect, useMemo } from 'react'
import useAuthStore from '@/store/authStore'
import useBuildStore from '@/store/buildStore'
import { describeBuild } from '@/utils/buildInfo'

// Frontend + backend build info for the sidebar and footer. Loads the backend
// part once per logged-in user; paths and database lines only for SUPER_ADMIN.
export default function useBuildInfo() {
  const user = useAuthStore(s => s.user)
  const superadmin = useAuthStore(s => s.roles.includes('SUPER_ADMIN'))
  const backend = useBuildStore(s => s.backend)
  const load = useBuildStore(s => s.load)

  useEffect(() => { load(user?.username) }, [user?.username, load])

  return useMemo(() => describeBuild(backend, superadmin), [backend, superadmin])
}
