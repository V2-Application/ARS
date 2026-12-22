import useAuthStore from '@/store/authStore'

// Which 1SZ ALC pages this user may open, and the links that reach them.
// No new permission codes: Prepare's route (/sz1-alloc/prepare) opens for any
// of its three tab codes (navRegistry `perms`), and each tab keeps its own code;
// Settings stays PAGE_1SZ_BASE. The old URLs (/base, /req, /gap) still work.
export const TAB_PERM = { supply: 'PAGE_1SZ_BASE', demand: 'PAGE_1SZ_REQ', gap: 'PAGE_1SZ_GAP' }
export const LEGACY_PATH = { supply: '/sz1-alloc/base', demand: '/sz1-alloc/req', gap: '/sz1-alloc/gap' }
const ORDER = ['supply', 'demand', 'gap']

// What the user may DO on each page: act('sessions', 'DELETE'). Page ids and their
// actions are declared in backend app/security/access_pages/sz1_alc.py (Settings → Roles).
export const PAGE_ID = { ...TAB_PERM, run: 'PAGE_1SZ_RUN', sessions: 'PAGE_1SZ_SESSIONS', settings: 'PAGE_1SZ_SETTINGS' }
export const STEP_TAB = { 1: 'supply', 2: 'demand' }
// readiness scope → the page its checks (and their CSV) belong to
export const SCOPE_TAB = { build1: 'supply', build2: 'demand', run: 'run' }
const PAGE_NAME = { supply: 'Prepare › Supply', demand: 'Prepare › Demand', gap: 'Prepare › Gap', run: 'Plan a run', sessions: 'Sessions', settings: 'Settings' }
const ACTION_NAME = { RUN: 'Run', EDIT: 'Edit', DELETE: 'Delete', EXPORT: 'Export', APPROVE: 'Approve' }
/** The tooltip for a control the user lacks the action for. */
export const needs = (page, action) => `Needs the ${ACTION_NAME[action] || action} permission on 1SZ ALC › ${PAGE_NAME[page] || page} (Settings → Roles).`

export function useSz1Access() {
  const { hasPermission, can } = useAuthStore()
  const tabs = Object.fromEntries(ORDER.map(t => [t, !!hasPermission(TAB_PERM[t])]))
  const page = ORDER.some(t => tabs[t])                 // /sz1-alloc/prepare: any of the three
  const hrefFor = tab => (page ? `/sz1-alloc/prepare?tab=${tab}` : LEGACY_PATH[tab])
  const first = ORDER.find(t => tabs[t])
  return {
    tabs, page,
    settings: tabs.supply,                              // /sz1-alloc/settings — PAGE_1SZ_BASE
    run: !!hasPermission('PAGE_1SZ_RUN'),
    sessions: !!hasPermission('PAGE_1SZ_SESSIONS'),
    act: (key, action) => !!can(PAGE_ID[key], action),
    hrefFor,
    prepareHref: first ? hrefFor(first) : null,
  }
}
