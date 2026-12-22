import { Outlet, useLocation } from 'react-router-dom'
import Sidebar from './Sidebar'
import Header from './Header'
import Footer from './Footer'
import ModuleGate from './ModuleGate'
import IdleSignOut from './IdleSignOut'
import JobsNote from './JobsNote'
import HeaderNamesLayer from '@/components/HeaderNamesLayer'
import useMediaQuery from '@/hooks/useMediaQuery'
import { useState, useEffect } from 'react'

export default function Layout() {
  // Rail collapse persists across reloads, like the sidebar's open section
  const [collapsed, setCollapsed] = useState(() => {
    try { return localStorage.getItem('ars_sidebar_collapsed') === '1' } catch { return false }
  })
  const toggleCollapsed = () => setCollapsed(c => {
    const next = !c
    try { localStorage.setItem('ars_sidebar_collapsed', next ? '1' : '0') } catch { /* private mode */ }
    return next
  })

  // Screen widths: phone < 768 (no rail, menu button opens a drawer),
  // tablet 768–1023 (icon rail, its toggle opens the drawer), desktop ≥ 1024
  // (rail or full sidebar as the user left it — unchanged).
  const isPhone = useMediaQuery('(max-width: 767px)')
  const isDesktop = useMediaQuery('(min-width: 1024px)')
  const [drawerOpen, setDrawerOpen] = useState(false)
  const location = useLocation()

  // Opening a page, or widening to desktop, closes the drawer
  useEffect(() => { setDrawerOpen(false) }, [location.pathname, isDesktop])

  useEffect(() => {
    if (!drawerOpen) return
    const onKey = (e) => { if (e.key === 'Escape') setDrawerOpen(false) }
    document.addEventListener('keydown', onKey)
    return () => document.removeEventListener('keydown', onKey)
  }, [drawerOpen])

  return (
    <div className="app-shell flex overflow-hidden bg-gray-50">
      {!isPhone && (
        <Sidebar
          collapsed={isDesktop ? collapsed : true}
          onToggle={isDesktop ? toggleCollapsed : () => setDrawerOpen(true)}
        />
      )}
      {!isDesktop && drawerOpen && (
        <>
          <div className="fixed inset-0 z-40 bg-black/40 animate-fade-in" onClick={() => setDrawerOpen(false)} aria-hidden="true" />
          <Sidebar drawer onToggle={() => setDrawerOpen(false)} />
        </>
      )}
      <div className="flex-1 min-w-0 flex flex-col overflow-hidden">
        <Header onMenu={isPhone ? () => setDrawerOpen(true) : undefined} />
        <JobsNote />
        <main className="flex-1 overflow-y-auto p-2 sm:p-3 lg:p-4">
          <div className="animate-fade-in">
            <ModuleGate><Outlet /></ModuleGate>
          </div>
        </main>
        <Footer />
      </div>
      <IdleSignOut />
      {/* header names on every table that is not a GhTable (plain tables, AG Grid) — user 2026-11-30 */}
      <HeaderNamesLayer />
    </div>
  )
}
