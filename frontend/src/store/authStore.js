import { create } from 'zustand'
import { authAPI, serverLogout } from '@/services/api'
import toast from 'react-hot-toast'

const useAuthStore = create((set, get) => ({
  user: null,
  isAuthenticated: !!localStorage.getItem('access_token'),
  loading: false,
  permissions: [],
  access: {},          // {page VIEW code: ['VIEW', 'EDIT', …]} from /auth/me (backend access_registry)
  roles: [],
  loginTime: localStorage.getItem('login_time') ? new Date(localStorage.getItem('login_time')) : null,

  login: async (username, password) => {
    set({ loading: true })
    try {
      const { data } = await authAPI.login(username, password)
      const loginTime = new Date()
      localStorage.setItem('access_token', data.access_token)
      localStorage.setItem('refresh_token', data.refresh_token)
      localStorage.setItem('login_time', loginTime.toISOString())
      set({ isAuthenticated: true, loading: false, loginTime })
      await get().fetchUser()
      toast.success('Login successful')
      return true
    } catch (e) {
      set({ loading: false })
      toast.error(e.response?.data?.detail || 'Login failed')
      return false
    }
  },

  fetchUser: async () => {
    try {
      const { data } = await authAPI.me()
      const u = data.data
      const storedLoginTime = localStorage.getItem('login_time')
      set({
        user: u,
        permissions: u.permissions || [],
        access: u.access || {},
        roles: (u.roles || []).map(r => r.role_name || r),
        isAuthenticated: true,
        loginTime: storedLoginTime ? new Date(storedLoginTime) : null,
      })
    } catch {
      set({ user: null, isAuthenticated: false, loginTime: null })
    }
  },

  // Also closes the server session (it used to stay active forever).
  // reason 'idle' = signed out by idle sign-out (SEC_IDLE_LOGOUT).
  logout: ({ reason } = {}) => {
    serverLogout(localStorage.getItem('access_token'))
    localStorage.clear()
    set({ user: null, isAuthenticated: false, permissions: [], access: {}, roles: [], loginTime: null })
    if (reason === 'idle') toast('Signed out after a period without activity. Your jobs keep running.', { duration: 10000 })
    else toast.success('Logged out')
  },

  hasPermission: (perm) => {
    const { roles, permissions } = get()
    if (roles.includes('SUPER_ADMIN')) return true
    return permissions.includes(perm)
  },

  // One action on a page, by the page's VIEW code (its `permission:` in navRegistry):
  // can('PAGE_GRID_HIERARCHY_REPORT', 'EDIT'). Actions: VIEW CREATE EDIT DELETE STATUS
  // RUN APPROVE UPLOAD EXPORT — whichever the page declares in access_registry.py.
  can: (view, action = 'VIEW') => {
    const { roles, access } = get()
    if (roles.includes('SUPER_ADMIN')) return true
    return !!access[view]?.includes(action)
  },

  hasRole: (role) => {
    return get().roles.includes(role)
  },

  isSuperAdmin: () => get().roles.includes('SUPER_ADMIN'),
}))

export default useAuthStore
