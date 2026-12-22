import { create } from 'zustand'
import { systemAPI } from '@/services/api'

// Backend build info from /system/build-info, loaded once per logged-in user.
// backend stays null while loading or when the backend predates the endpoint.
const useBuildStore = create((set, get) => ({
  backend: null,
  forUser: null,

  load: async (userKey) => {
    if (!userKey || get().forUser === userKey) return
    set({ forUser: userKey, backend: null })
    try {
      const { data } = await systemAPI.buildInfo()
      if (get().forUser === userKey) set({ backend: data.data })
    } catch {
      /* older backend without the endpoint, or offline: badge shows frontend only */
    }
  },
}))

export default useBuildStore
