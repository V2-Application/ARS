import { Routes, Route, Navigate, useLocation } from 'react-router-dom'
import { useEffect, Component, lazy, Suspense } from 'react'
import useAuthStore from '@/store/authStore'
import { useTablePrefs, ensureTablePrefs, resetTablePrefs } from '@/store/tablePrefs'
import { rememberReturn } from '@/utils/returnTo'
import Layout from '@/components/layout/Layout'
import { HomeRedirect } from '@/components/layout/ModuleGate'
import FaConsBusyBar from '@/components/facons/FaConsBusyBar'

// Eager-load: login (always needed on first paint)
import LoginPage from '@/pages/LoginPage'

// Lazy-load: all other pages (loaded on-demand, reduces initial bundle ~35%)
const TablesPage             = lazy(() => import('@/pages/TablesPage'))
const TableDataPage          = lazy(() => import('@/pages/TableDataPage'))
const CreateTablePage        = lazy(() => import('@/pages/CreateTablePage'))
const UploadPage             = lazy(() => import('@/pages/UploadPage'))
const ExportPage             = lazy(() => import('@/pages/ExportPage'))
const DataEditorPage         = lazy(() => import('@/pages/DataEditorPage'))
const UsersPage              = lazy(() => import('@/pages/UsersPage'))
const RolesPage              = lazy(() => import('@/pages/RolesPage'))
const ApprovalsPage          = lazy(() => import('@/pages/ApprovalsPage'))
const AuditPage              = lazy(() => import('@/pages/AuditPage'))
const RLSPage                = lazy(() => import('@/pages/RLSPage'))
const TableManagementPage    = lazy(() => import('@/pages/TableManagementPage'))
const SettingsPage           = lazy(() => import('@/pages/SettingsPage'))
const MSAStockCalculationPage= lazy(() => import('@/pages/MSAStockCalculationPage'))
const JobsDashboardPage      = lazy(() => import('@/pages/JobsDashboardPage'))
const StoreStockPage         = lazy(() => import('@/pages/StoreStockPage'))
const GridBuilderPage        = lazy(() => import('@/pages/GridBuilderPage'))
const MergeRulesPage         = lazy(() => import('@/pages/MergeRulesPage'))
const LookupArtMasterPage    = lazy(() => import('@/pages/LookupArtMasterPage'))
const ListingPage            = lazy(() => import('@/pages/ListingPage'))
const ListingLogsPage        = lazy(() => import('@/pages/ListingLogsPage'))
const RunParamsPage          = lazy(() => import('@/pages/RunParamsPage'))
const PendingDeliveryOrderPage   = lazy(() => import('@/pages/PendingDeliveryOrderPage'))
const PendAlcRecoPage            = lazy(() => import('@/pages/PendAlcRecoPage'))
const PendAlcBdcGeneratePage     = lazy(() => import('@/pages/PendAlcBdcGeneratePage'))
const PendAlcBdcHoldPage         = lazy(() => import('@/pages/PendAlcBdcHoldPage'))
const PendAlcBdcCheckPage        = lazy(() => import('@/pages/PendAlcBdcCheckPage'))
const StoreBdcSchedulePage       = lazy(() => import('@/pages/StoreBdcSchedulePage'))
const ScheduleAuditPage          = lazy(() => import('@/pages/ScheduleAuditPage'))
const PendAlcOperationsPage      = lazy(() => import('@/pages/PendAlcOperationsPage'))
const ManualPendAlcPage          = lazy(() => import('@/pages/ManualPendAlcPage'))
const AdhocClosePage             = lazy(() => import('@/pages/AdhocClosePage'))
const PendAlcTrendPage           = lazy(() => import('@/pages/PendAlcTrendPage'))
const OpenBdcReportPage          = lazy(() => import('@/pages/OpenBdcReportPage'))
const HoldDashboardPage      = lazy(() => import('@/pages/HoldDashboardPage'))
const GapReportPage          = lazy(() => import('@/pages/GapReportPage'))
const MsaAllocReviewPage     = lazy(() => import('@/pages/MsaAllocReviewPage'))
const GridHierarchyReportPage = lazy(() => import('@/pages/GridHierarchyReportPage'))
const GridStockValidationPage = lazy(() => import('@/pages/GridStockValidationPage'))
const MsaOptionStatusPage = lazy(() => import('@/pages/MsaOptionStatusPage'))
const SlotBoardPage = lazy(() => import('@/pages/SlotBoardPage'))
const ContPlanPage = lazy(() => import('@/pages/ContPlanPage'))
const SizeSwapReportPage     = lazy(() => import('@/pages/SizeSwapReportPage'))
const AlcReportPage          = lazy(() => import('@/pages/AlcReportPage'))
const SizeAVarArtPage        = lazy(() => import('@/pages/SizeAVarArtPage'))
const ChecklistPage          = lazy(() => import('@/pages/ChecklistPage'))
const TempDBAdminPage        = lazy(() => import('@/pages/TempDBAdminPage'))
const DevSyncManagerPage     = lazy(() => import('@/pages/DevSyncManagerPage'))
const DataDictionaryPage     = lazy(() => import('@/pages/DataDictionaryPage'))
const ReportGenerationPage   = lazy(() => import('@/pages/ReportGenerationPage'))
const DailyActivityLogPage   = lazy(() => import('@/pages/DailyActivityLogPage'))
const UpcStoreTrackingPage   = lazy(() => import('@/pages/UpcStoreTrackingPage'))
const ReleaseNotesPage       = lazy(() => import('@/pages/ReleaseNotesPage'))
const BusinessRulesPage      = lazy(() => import('@/pages/BusinessRulesPage'))
const HistoryArchivePage     = lazy(() => import('@/pages/HistoryArchivePage'))
const SapConnectionPage      = lazy(() => import('@/pages/SapConnectionPage'))
const SapPullsPage           = lazy(() => import('@/pages/SapPullsPage'))
const SapExplorerPage        = lazy(() => import('@/pages/SapExplorerPage'))
const SapRunsPage            = lazy(() => import('@/pages/SapRunsPage'))
const GetDataOverviewPage    = lazy(() => import('@/pages/getdata/GetDataOverviewPage'))
const GetDataViewsPage       = lazy(() => import('@/pages/getdata/GetDataViewsPage'))
const GetDataJobsPage        = lazy(() => import('@/pages/getdata/GetDataJobsPage'))
const GetDataRunsPage        = lazy(() => import('@/pages/getdata/GetDataRunsPage'))
const GetDataFailuresPage    = lazy(() => import('@/pages/getdata/GetDataFailuresPage'))
const GetDataArchivePage     = lazy(() => import('@/pages/getdata/GetDataArchivePage'))
const GetDataComingSoonPage  = lazy(() => import('@/pages/getdata/GetDataComingSoonPage'))
const GetDataHelpPage        = lazy(() => import('@/pages/getdata/GetDataHelpPage'))
const FaConsPlaceholderPage  = lazy(() => import('@/pages/FaConsPlaceholderPage'))
const FaConsMbqMasterPage    = lazy(() => import('@/pages/FaConsMbqMasterPage'))
const FaConsSlocSettingsPage = lazy(() => import('@/pages/FaConsSlocSettingsPage'))
const FaConsStockPage        = lazy(() => import('@/pages/FaConsStockPage'))
const FaConsStoreListPage    = lazy(() => import('@/pages/FaConsStoreListPage'))
const FaConsAllocPage        = lazy(() => import('@/pages/FaConsAllocPage'))
const FaConsHelpPage         = lazy(() => import('@/pages/FaConsHelpPage'))
const BinAllocHelpPage       = lazy(() => import('@/pages/BinAllocHelpPage'))
const B2BOverviewPage        = lazy(() => import('@/pages/b2b/B2BOverviewPage'))
const B2BUploadPage          = lazy(() => import('@/pages/b2b/B2BUploadPage'))
const B2BSettingsPage        = lazy(() => import('@/pages/b2b/B2BSettingsPage'))
const B2BMbqPage             = lazy(() => import('@/pages/b2b/B2BMbqPage'))
const B2BRunPage             = lazy(() => import('@/pages/b2b/B2BRunPage'))
const B2BSessionsPage        = lazy(() => import('@/pages/b2b/B2BSessionsPage'))
const B2BGapPage             = lazy(() => import('@/pages/b2b/B2BGapPage'))
const B2BExtractPage         = lazy(() => import('@/pages/b2b/B2BExtractPage'))
const Sz1OverviewPage        = lazy(() => import('@/pages/sz1/Sz1OverviewPage'))
const Sz1PreparePage         = lazy(() => import('@/pages/sz1/Sz1PreparePage'))
const Sz1PrepareLegacy       = lazy(() => import('@/pages/sz1/Sz1PreparePage').then(m => ({ default: m.Sz1PrepareLegacy })))
const Sz1SettingsPage        = lazy(() => import('@/pages/sz1/Sz1SettingsPage'))
const Sz1RunPage             = lazy(() => import('@/pages/sz1/Sz1RunPage'))
const Sz1SessionsPage        = lazy(() => import('@/pages/sz1/Sz1SessionsPage'))
const Sz1HelpPage            = lazy(() => import('@/pages/sz1/Sz1HelpPage'))
const Bin2BinOverviewPage    = lazy(() => import('@/pages/bin2bin/Bin2BinOverviewPage'))
const Bin2BinPreparePage     = lazy(() => import('@/pages/bin2bin/Bin2BinPreparePage'))
const Bin2BinRunPage         = lazy(() => import('@/pages/bin2bin/Bin2BinRunPage'))
const Bin2BinSessionsPage    = lazy(() => import('@/pages/bin2bin/Bin2BinSessionsPage'))
const Bin2BinApprovePage     = lazy(() => import('@/pages/bin2bin/Bin2BinApprovePage'))
const Bin2BinSettingsPage    = lazy(() => import('@/pages/bin2bin/Bin2BinSettingsPage'))
const Bin2BinHelpPage        = lazy(() => import('@/pages/bin2bin/Bin2BinHelpPage'))

function PageLoader() {
  return (
    <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'center', height: '60vh', color: '#94a3b8' }}>
      <div style={{ textAlign: 'center' }}>
        <div style={{ width: 32, height: 32, border: '3px solid #e2e8f0', borderTopColor: '#4f46e5', borderRadius: '50%', animation: 'spin 0.8s linear infinite', margin: '0 auto 12px' }} />
        Loading...
      </div>
      <style>{`@keyframes spin { to { transform: rotate(360deg) } }`}</style>
    </div>
  )
}

class ErrorBoundary extends Component {
  constructor(props) { super(props); this.state = { error: null } }
  static getDerivedStateFromError(error) { return { error } }
  componentDidCatch(error, info) { console.error('ErrorBoundary caught:', error, info) }
  render() {
    if (this.state.error) {
      return (
        <div style={{ padding: 40, color: '#dc2626' }}>
          <h2 style={{ marginBottom: 10 }}>Page Error</h2>
          <pre style={{ whiteSpace: 'pre-wrap', fontSize: 13, background: '#fef2f2', padding: 16, borderRadius: 8 }}>
            {this.state.error.message}{'\n'}{this.state.error.stack}
          </pre>
          <button onClick={() => this.setState({ error: null })} style={{ marginTop: 10, padding: '6px 16px', cursor: 'pointer' }}>
            Retry
          </button>
        </div>
      )
    }
    return this.props.children
  }
}

function ProtectedRoute({ children, permission, superadminOnly }) {
  const { isAuthenticated, hasPermission, isSuperAdmin } = useAuthStore()
  const location = useLocation()
  // table views (the admin defaults + the user's own, store/tablePrefs) load once at sign-in, before a
  // page draws, so every table opens with its saved view; signed out → forgotten
  const tp = useTablePrefs()
  useEffect(() => { if (isAuthenticated) ensureTablePrefs(); else resetTablePrefs() }, [isAuthenticated])
  if (!isAuthenticated) {
    // a link from a mail (e.g. a failed Get Data run) opens its page after the login
    rememberReturn(location.pathname + location.search)
    return <Navigate to="/login" replace />
  }
  if (!tp.loaded) return <PageLoader />
  if (superadminOnly && !isSuperAdmin()) {
    return <div className="p-10 text-center text-gray-500">Access denied. Superadmin only.</div>
  }
  if (permission && !hasPermission(permission)) {
    return <div className="p-10 text-center text-gray-500">Access denied. You don't have the required permission.</div>
  }
  return children
}

export default function App() {
  const { isAuthenticated, fetchUser } = useAuthStore()

  useEffect(() => {
    if (isAuthenticated) fetchUser()
  }, [])

  return (
    <>
    <FaConsBusyBar />
    <Suspense fallback={<PageLoader />}>
    <Routes>
      <Route path="/login" element={<LoginPage />} />
      <Route path="/" element={<ProtectedRoute><Layout /></ProtectedRoute>}>
        {/* Home = first page the role can open */}
        <Route index element={<HomeRedirect />} />
        {/* Data Management */}
        <Route path="tables" element={<ProtectedRoute permission="DATA_VIEW"><TablesPage /></ProtectedRoute>} />
        <Route path="tables/create" element={<ProtectedRoute permission="TABLE_CREATE"><CreateTablePage /></ProtectedRoute>} />
        <Route path="tables/:tableName" element={<ProtectedRoute permission="DATA_VIEW"><TableDataPage /></ProtectedRoute>} />
        <Route path="upload" element={<ProtectedRoute permission="DATA_UPLOAD"><UploadPage /></ProtectedRoute>} />
        <Route path="export" element={<ProtectedRoute permission="DATA_EXPORT"><ExportPage /></ProtectedRoute>} />
        <Route path="jobs" element={<ProtectedRoute permission="JOBS_VIEW"><JobsDashboardPage /></ProtectedRoute>} />
        <Route path="editor" element={<ProtectedRoute permission="DATA_EDITOR"><DataEditorPage /></ProtectedRoute>} />
        <Route path="data-dictionary" element={<ErrorBoundary><DataDictionaryPage /></ErrorBoundary>} />
        {/* Data Preparation */}
        <Route path="msa" element={<ProtectedRoute permission="MSA_VIEW"><MSAStockCalculationPage /></ProtectedRoute>} />
        <Route path="data-validation/store-sloc" element={<ProtectedRoute permission="STORE_SLOC_VIEW"><StoreStockPage /></ProtectedRoute>} />
        <Route path="data-validation/checklist" element={<ProtectedRoute permission="CHECKLIST_VIEW"><ChecklistPage /></ProtectedRoute>} />
        {/* Data Preparation - Grid Builder */}
        <Route path="data-prep/store-stock" element={<ProtectedRoute permission="GRID_VIEW"><GridBuilderPage /></ProtectedRoute>} />
        <Route path="data-prep/merge-rules" element={<ProtectedRoute permission="GRID_VIEW"><MergeRulesPage /></ProtectedRoute>} />
        <Route path="data-prep/lookup-art-master" element={<ProtectedRoute permission="LOOKUP_VIEW"><LookupArtMasterPage /></ProtectedRoute>} />
        <Route path="data-prep/listing" element={<ErrorBoundary><ListingPage /></ErrorBoundary>} />
        <Route path="data-prep/listing/logs" element={<ErrorBoundary><ListingLogsPage /></ErrorBoundary>} />
        <Route path="data-prep/listing/run-params" element={<ErrorBoundary><RunParamsPage /></ErrorBoundary>} />
        {/* Reports */}
        <Route path="reports/generation" element={<ErrorBoundary><ReportGenerationPage /></ErrorBoundary>} />
        {/* Pending Allocation › Report removed 2026-11-24 — old links open Reconciliation. */}
        <Route path="reports/pend-alc" element={<Navigate to="/pend-alc/reco" replace />} />
        <Route path="reports/hold" element={<ErrorBoundary><HoldDashboardPage /></ErrorBoundary>} />
        <Route path="reports/gap" element={<ProtectedRoute permission="ALLOC_READ"><ErrorBoundary><GapReportPage /></ErrorBoundary></ProtectedRoute>} />
        {/* UPC Store Tracking — store-opening lifecycle tracker */}
        <Route path="reports/upc-tracking" element={<ErrorBoundary><UpcStoreTrackingPage /></ErrorBoundary>} />
        <Route path="reports/msa-alloc" element={<ErrorBoundary><MsaAllocReviewPage /></ErrorBoundary>} />
        <Route path="reports/grid-hierarchy" element={<ErrorBoundary><GridHierarchyReportPage /></ErrorBoundary>} />
        <Route path="reports/grid-stock" element={<ErrorBoundary><GridStockValidationPage /></ErrorBoundary>} />
        <Route path="reports/msa-option-status" element={<ErrorBoundary><MsaOptionStatusPage /></ErrorBoundary>} />
        <Route path="reports/slot-board" element={<ErrorBoundary><SlotBoardPage /></ErrorBoundary>} />
        <Route path="reports/cont-plan" element={<ErrorBoundary><ContPlanPage /></ErrorBoundary>} />
        <Route path="reports/size-swap" element={<ErrorBoundary><SizeSwapReportPage /></ErrorBoundary>} />
        <Route path="reports/alc-report" element={<ErrorBoundary><AlcReportPage /></ErrorBoundary>} />
        <Route path="master/size-a-var-art" element={<ErrorBoundary><SizeAVarArtPage /></ErrorBoundary>} />
        <Route path="release-notes" element={<ErrorBoundary><ReleaseNotesPage /></ErrorBoundary>} />
        {/* SAP Integration — read-only pulls from SAP into local SAP_* tables */}
        <Route path="sap/connection" element={<ErrorBoundary><SapConnectionPage /></ErrorBoundary>} />
        <Route path="sap/pulls" element={<ErrorBoundary><SapPullsPage /></ErrorBoundary>} />
        <Route path="sap/explorer" element={<ErrorBoundary><SapExplorerPage /></ErrorBoundary>} />
        <Route path="sap/runs" element={<ErrorBoundary><SapRunsPage /></ErrorBoundary>} />
        {/* Get Data — outside sources → local SQL on a schedule (manual/get_data.md) */}
        <Route path="get-data"                 element={<Navigate to="/get-data/overview" replace />} />
        <Route path="get-data/overview"        element={<ErrorBoundary><GetDataOverviewPage /></ErrorBoundary>} />
        <Route path="get-data/snowflake/views" element={<ErrorBoundary><GetDataViewsPage /></ErrorBoundary>} />
        <Route path="get-data/snowflake/jobs"  element={<ErrorBoundary><GetDataJobsPage /></ErrorBoundary>} />
        <Route path="get-data/runs"            element={<ErrorBoundary><GetDataRunsPage /></ErrorBoundary>} />
        <Route path="get-data/failures"        element={<ErrorBoundary><GetDataFailuresPage /></ErrorBoundary>} />
        <Route path="get-data/archive"         element={<ErrorBoundary><GetDataArchivePage /></ErrorBoundary>} />
        <Route path="get-data/excel"           element={<ErrorBoundary><GetDataComingSoonPage source="excel" /></ErrorBoundary>} />
        <Route path="get-data/datav2"          element={<ErrorBoundary><GetDataComingSoonPage source="datav2" /></ErrorBoundary>} />
        <Route path="get-data/sap"             element={<ErrorBoundary><GetDataComingSoonPage source="sap" /></ErrorBoundary>} />
        <Route path="get-data/help"            element={<ErrorBoundary><GetDataHelpPage /></ErrorBoundary>} />
        {/* FA & CONS — data foundation (built) + allocation pages (WIP, see manual/fa_cons.md) */}
        <Route path="fa-cons/mbq-master" element={<ErrorBoundary><FaConsMbqMasterPage /></ErrorBoundary>} />
        <Route path="fa-cons/sloc-settings" element={<ErrorBoundary><FaConsSlocSettingsPage /></ErrorBoundary>} />
        <Route path="fa-cons/stock" element={<ErrorBoundary><FaConsStockPage /></ErrorBoundary>} />
        <Route path="fa-cons/store-list" element={<ErrorBoundary><FaConsStoreListPage /></ErrorBoundary>} />
        <Route path="fa-cons/allocation" element={<ErrorBoundary><FaConsAllocPage /></ErrorBoundary>} />
        {/* FA & CONS › Pending Alloc + Gap Report removed 2026-11-30: pending is managed in Reconciliation */}
        <Route path="fa-cons/pending" element={<Navigate to="/pend-alc/reco" replace />} />
        <Route path="fa-cons/project-store" element={<ErrorBoundary><FaConsPlaceholderPage title="Project Store Allocation" description="Allocate the daily balance requirement for new/UPC project stores against DC + store stock, against an MBQ and priority master supplied by the project team, until the balance requirement reaches zero." /></ErrorBoundary>} />
        <Route path="fa-cons/consumables" element={<ErrorBoundary><FaConsPlaceholderPage title="Consumables Allocation" description="Daily pan-India consumables allocation with an auto-computed MBQ = MIN(max-hold capacity, 15-day sale) + per-day sale × cover days." /></ErrorBoundary>} />
        <Route path="fa-cons/gap-report" element={<Navigate to="/fa-cons/allocation" replace />} />
        <Route path="fa-cons/help" element={<ErrorBoundary><FaConsHelpPage /></ErrorBoundary>} />
        {/* GRT ALC — Bin-to-Bin Transfer (bin_alloc.md). Phase 1: overview, upload, settings. */}
        <Route path="bin-alloc"             element={<Navigate to="/bin-alloc/overview" replace />} />
        <Route path="bin-alloc/overview"    element={<ErrorBoundary><B2BOverviewPage /></ErrorBoundary>} />
        <Route path="bin-alloc/upload"      element={<ErrorBoundary><B2BUploadPage /></ErrorBoundary>} />
        <Route path="bin-alloc/settings"    element={<ErrorBoundary><B2BSettingsPage /></ErrorBoundary>} />
        <Route path="bin-alloc/mbq"         element={<ErrorBoundary><B2BMbqPage /></ErrorBoundary>} />
        <Route path="bin-alloc/run"         element={<ErrorBoundary><B2BRunPage /></ErrorBoundary>} />
        <Route path="bin-alloc/sessions"    element={<ErrorBoundary><B2BSessionsPage /></ErrorBoundary>} />
        <Route path="bin-alloc/gap-report"  element={<ErrorBoundary><B2BGapPage /></ErrorBoundary>} />
        <Route path="bin-alloc/extract"     element={<ErrorBoundary><B2BExtractPage /></ErrorBoundary>} />
        <Route path="bin-alloc/help"        element={<ErrorBoundary><BinAllocHelpPage /></ErrorBoundary>} />
        {/* The July placeholders' routes, kept so old links land somewhere useful. */}
        <Route path="bin-alloc/bin-master"  element={<Navigate to="/bin-alloc/upload" replace />} />
        <Route path="bin-alloc/requirement" element={<Navigate to="/bin-alloc/upload" replace />} />
        <Route path="bin-alloc/results"     element={<Navigate to="/bin-alloc/sessions" replace />} />
        <Route path="bin-alloc/log"         element={<Navigate to="/bin-alloc/sessions" replace />} />
        {/* 1SZ ALC — size allocation of broken-size RDC stock (sz1_alloc.md).
            Overview · Prepare (tabs supply | demand | gap) · Plan a run · Sessions · Settings · Help.
            The old /base, /req, /gap URLs open the matching Prepare tab. */}
        <Route path="sz1-alloc"             element={<ErrorBoundary><Sz1OverviewPage /></ErrorBoundary>} />
        <Route path="sz1-alloc/prepare"     element={<ErrorBoundary><Sz1PreparePage /></ErrorBoundary>} />
        <Route path="sz1-alloc/base"        element={<ErrorBoundary><Sz1PrepareLegacy key="supply" tab="supply" /></ErrorBoundary>} />
        <Route path="sz1-alloc/req"         element={<ErrorBoundary><Sz1PrepareLegacy key="demand" tab="demand" /></ErrorBoundary>} />
        <Route path="sz1-alloc/gap"         element={<ErrorBoundary><Sz1PrepareLegacy key="gap" tab="gap" /></ErrorBoundary>} />
        <Route path="sz1-alloc/run"         element={<ErrorBoundary><Sz1RunPage /></ErrorBoundary>} />
        <Route path="sz1-alloc/sessions"    element={<ErrorBoundary><Sz1SessionsPage /></ErrorBoundary>} />
        <Route path="sz1-alloc/settings"    element={<ErrorBoundary><Sz1SettingsPage /></ErrorBoundary>} />
        <Route path="sz1-alloc/help"        element={<ErrorBoundary><Sz1HelpPage /></ErrorBoundary>} />
        {/* BIN2BIN ALC — whole-bin allocation (docs/BIN2BIN_ALC_BLUEPRINT.md).
            Overview · 1 Prepare (tabs A store list | B bin inventory | C requirement | D validate & freeze)
            · 2 Run · 3 Sessions · Settings · Help. */}
        <Route path="bin2bin"               element={<ErrorBoundary><Bin2BinOverviewPage /></ErrorBoundary>} />
        <Route path="bin2bin/prepare"       element={<ErrorBoundary><Bin2BinPreparePage /></ErrorBoundary>} />
        <Route path="bin2bin/run"           element={<ErrorBoundary><Bin2BinRunPage /></ErrorBoundary>} />
        <Route path="bin2bin/sessions"      element={<ErrorBoundary><Bin2BinSessionsPage /></ErrorBoundary>} />
        <Route path="bin2bin/approve"       element={<ErrorBoundary><Bin2BinApprovePage /></ErrorBoundary>} />
        <Route path="bin2bin/settings"      element={<ErrorBoundary><Bin2BinSettingsPage /></ErrorBoundary>} />
        <Route path="bin2bin/help"          element={<ErrorBoundary><Bin2BinHelpPage /></ErrorBoundary>} />
        {/* Pending Allocation Lifecycle */}
        {/* Overview removed 2026-11-24 — its MODE / SOURCE / MAJ_CAT tables are on Reconciliation. */}
        <Route path="pend-alc/overview"      element={<Navigate to="/pend-alc/reco" replace />} />
        <Route path="pend-alc/manual-entry"  element={<ErrorBoundary><ManualPendAlcPage /></ErrorBoundary>} />
        <Route path="pend-alc/adhoc-close"   element={<ErrorBoundary><AdhocClosePage /></ErrorBoundary>} />
        <Route path="pend-alc/trend"         element={<ErrorBoundary><PendAlcTrendPage /></ErrorBoundary>} />
        <Route path="pend-alc/open-bdc"      element={<ErrorBoundary><OpenBdcReportPage /></ErrorBoundary>} />
        {/* Legacy route — keep working for any bookmarked links. */}
        <Route path="reports/open-bdc"       element={<ErrorBoundary><OpenBdcReportPage /></ErrorBoundary>} />
        <Route path="pend-alc/do-entry"      element={<ErrorBoundary><PendingDeliveryOrderPage /></ErrorBoundary>} />
        <Route path="pend-alc/generate-bdc"  element={<ErrorBoundary><PendAlcBdcGeneratePage /></ErrorBoundary>} />
        <Route path="pend-alc/bdc-hold"      element={<ErrorBoundary><PendAlcBdcHoldPage /></ErrorBoundary>} />
        <Route path="pend-alc/bdc-check"     element={<ErrorBoundary><PendAlcBdcCheckPage /></ErrorBoundary>} />
        <Route path="pend-alc/reco"          element={<ErrorBoundary><PendAlcRecoPage /></ErrorBoundary>} />
        <Route path="pend-alc/schedule"        element={<ErrorBoundary><StoreBdcSchedulePage /></ErrorBoundary>} />
        <Route path="pend-alc/schedule-audit"  element={<ErrorBoundary><ScheduleAuditPage /></ErrorBoundary>} />
        <Route path="pend-alc/operations"      element={<ErrorBoundary><PendAlcOperationsPage /></ErrorBoundary>} />
        {/* Settings / Admin */}
        <Route path="settings" element={<ProtectedRoute permission="ADMIN_SETTINGS"><SettingsPage /></ProtectedRoute>} />
        <Route path="settings/business-rules" element={<ProtectedRoute superadminOnly><ErrorBoundary><BusinessRulesPage /></ErrorBoundary></ProtectedRoute>} />
        <Route path="settings/history-archive" element={<ProtectedRoute superadminOnly><ErrorBoundary><HistoryArchivePage /></ErrorBoundary></ProtectedRoute>} />
        <Route path="settings/tables" element={<ProtectedRoute permission="TABLE_ALTER"><TableManagementPage /></ProtectedRoute>} />
        <Route path="settings/users" element={<ProtectedRoute permission="ADMIN_USERS_READ"><UsersPage /></ProtectedRoute>} />
        <Route path="settings/roles" element={<ProtectedRoute permission="ADMIN_ROLES_MANAGE"><RolesPage /></ProtectedRoute>} />
        <Route path="settings/approvals" element={<ProtectedRoute permission="ADMIN_APPROVALS"><ErrorBoundary><ApprovalsPage /></ErrorBoundary></ProtectedRoute>} />
        <Route path="settings/rls" element={<ProtectedRoute permission="ADMIN_RLS_MANAGE"><RLSPage /></ProtectedRoute>} />
        <Route path="settings/audit" element={<ProtectedRoute permission="ADMIN_AUDIT_READ"><AuditPage /></ProtectedRoute>} />
        <Route path="settings/tempdb" element={<ErrorBoundary><TempDBAdminPage /></ErrorBoundary>} />
        <Route path="settings/activity-log" element={<ProtectedRoute superadminOnly><ErrorBoundary><DailyActivityLogPage /></ErrorBoundary></ProtectedRoute>} />
        <Route path="settings/dev-sync" element={<ProtectedRoute superadminOnly><ErrorBoundary><DevSyncManagerPage /></ErrorBoundary></ProtectedRoute>} />
        {/* Legacy routes - redirect to new paths */}
        <Route path="admin/users" element={<Navigate to="/settings/users" replace />} />
        <Route path="admin/roles" element={<Navigate to="/settings/roles" replace />} />
        <Route path="admin/rls" element={<Navigate to="/settings/rls" replace />} />
        <Route path="admin/audit" element={<Navigate to="/settings/audit" replace />} />
      </Route>
      <Route path="*" element={<Navigate to="/" replace />} />
    </Routes>
    </Suspense>
    </>
  )
}
