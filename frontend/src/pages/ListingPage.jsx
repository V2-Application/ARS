/**
 * ListingPage — Build & view ARS_LISTING master table (Data Preparation)
 */
import React, { useState, useEffect, useCallback, useRef, useMemo } from 'react'
import { useNavigate } from 'react-router-dom'
import { listingAPI, gridBuilderAPI, pendAlcAPI, slotBoardAPI } from '@/services/api'
import toast from 'react-hot-toast'
import {
  List, RefreshCw, Loader2, Database, Play, Pause, ChevronLeft, ChevronRight,
  Eye, BarChart3, Search, Filter, Download, X, XCircle, Square, Cpu, Zap,
  ChevronDown, ChevronUp, Activity, Clock, FileText, Maximize2, AlertTriangle,
  Calendar,
  Sliders,
} from 'lucide-react'
import { C } from '@/theme/colors'
import { fmtDateTime, fmtTime, todayIst } from '@/utils/istTime'
import { BarChart, Bar, PieChart, Pie, Cell, XAxis, YAxis, CartesianGrid, Tooltip, Legend, ResponsiveContainer } from 'recharts'
import * as XLSX from 'xlsx'
import useAuthStore from '@/store/authStore'
import ScopeNote from '@/components/rls/ScopeNote'
import SearchSelect from '@/components/filters/SearchSelect'
import { AllocNoteCell, AllocResultChip } from '@/components/reports/AllocNoteCell'
import MixFactorWindow from '@/components/listing/MixFactorWindow'
import { ApproveBlockHover, approveBlockedStyle } from '@/components/listing/ApproveBlockHover'
import { confirmDialog, promptDialog } from '@/components/ui/ConfirmDialog'
import SizeUpliftWindow from '@/components/listing/SizeUpliftWindow'

// Page id + actions: backend app/security/access_pages/listing_alloc.py (Settings → Roles)
const LISTING_PAGE = 'PAGE_LISTING'
const noPerm = (what) => `Needs the Listing › ${what} permission (Settings → Roles)`

/* Searchable Multi-Select — shared since 2026-11-30: components/filters/SearchSelect.jsx */

/* ── Dropdown Multi-Select (opens on click, shows all items as checkboxes) ── */
function DropdownMultiSelect({ label, items, selected, setSelected, placeholder }) {
  const [open, setOpen] = useState(false)
  const [search, setSearch] = useState('')
  const ref = useRef(null)

  useEffect(() => {
    const handler = (e) => { if (ref.current && !ref.current.contains(e.target)) { setOpen(false); setSearch('') } }
    document.addEventListener('mousedown', handler)
    return () => document.removeEventListener('mousedown', handler)
  }, [])

  const filtered = search
    ? items.filter(s => s.toLowerCase().includes(search.toLowerCase()))
    : items

  const toggle = (item) => {
    setSelected(prev => prev.includes(item) ? prev.filter(x => x !== item) : [...prev, item])
  }

  const displayLabel = selected.length === 0
    ? (placeholder || 'All (no filter)')
    : selected.length === 1
      ? selected[0]
      : `${selected[0]} +${selected.length - 1} more`

  return (
    <div ref={ref} style={{ background: C.card, border: `1px solid ${C.cardBorder}`, borderRadius: 8, padding: 12, position: 'relative' }}>
      <div style={{ fontSize: 11, fontWeight: 700, color: C.text, marginBottom: 4, display: 'flex', alignItems: 'center', gap: 4 }}>
        <Filter size={11} color={C.primary}/>
        {label}
        {selected.length > 0 && (
          <span style={{ fontSize: 9, fontWeight: 700, color: '#fff', background: C.primary,
            padding: '1px 5px', borderRadius: 3, marginLeft: 2 }}>
            {selected.length}
          </span>
        )}
        {selected.length === 0 && (
          <span style={{ fontSize: 9, color: C.textMuted, fontWeight: 400 }}>All</span>
        )}
      </div>

      {/* Trigger button */}
      <button
        onClick={() => setOpen(o => !o)}
        style={{
          width: '100%', display: 'flex', alignItems: 'center', justifyContent: 'space-between',
          height: 28, padding: '0 8px', borderRadius: 4, border: `1px solid ${open ? C.primary : '#e2e8f0'}`,
          background: '#fff', cursor: 'pointer', fontSize: 10, color: selected.length ? C.text : C.textMuted,
          outline: 'none', boxSizing: 'border-box',
        }}>
        <span style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{displayLabel}</span>
        <ChevronDown size={11} style={{ flexShrink: 0, marginLeft: 4, color: C.textSub, transform: open ? 'rotate(180deg)' : 'none', transition: 'transform 0.15s' }}/>
      </button>

      {/* Dropdown panel */}
      {open && (
        <div style={{
          position: 'absolute', top: 'calc(100% - 4px)', left: 0, right: 0, zIndex: 50,
          background: '#fff', border: `1px solid ${C.primary}`, borderRadius: 6,
          boxShadow: '0 6px 20px rgba(0,0,0,0.12)', paddingBottom: 4,
        }}>
          {/* Search inside dropdown */}
          {items.length > 8 && (
            <div style={{ padding: '6px 8px 4px', borderBottom: '1px solid #f1f5f9' }}>
              <input
                autoFocus
                value={search}
                onChange={e => setSearch(e.target.value)}
                placeholder="Search..."
                style={{ width: '100%', height: 22, fontSize: 9, padding: '0 6px', borderRadius: 4,
                  border: '1px solid #e2e8f0', outline: 'none', boxSizing: 'border-box' }}/>
            </div>
          )}
          {/* Clear / Select All row */}
          <div style={{ display: 'flex', justifyContent: 'space-between', padding: '4px 8px 2px', borderBottom: '1px solid #f1f5f9' }}>
            <button onClick={() => setSelected([])}
              style={{ fontSize: 8, color: C.red, background: 'none', border: 'none', cursor: 'pointer', padding: 0 }}>
              Clear all
            </button>
            <button onClick={() => setSelected(filtered)}
              style={{ fontSize: 8, color: C.primary, background: 'none', border: 'none', cursor: 'pointer', padding: 0 }}>
              Select all
            </button>
          </div>
          {/* Items */}
          <div style={{ maxHeight: 160, overflowY: 'auto' }}>
            {filtered.length === 0 ? (
              <div style={{ padding: '6px 8px', fontSize: 9, color: C.textMuted }}>No match</div>
            ) : filtered.map(item => {
              const isSel = selected.includes(item)
              return (
                <label key={item}
                  style={{
                    display: 'flex', alignItems: 'center', gap: 6, padding: '3px 10px',
                    cursor: 'pointer', fontSize: 10,
                    background: isSel ? C.primaryLt : 'transparent',
                    color: isSel ? C.primary : C.text,
                    fontWeight: isSel ? 600 : 400,
                  }}>
                  <input type="checkbox" checked={isSel} onChange={() => toggle(item)}
                    style={{ accentColor: C.primary, width: 11, height: 11, flexShrink: 0 }}/>
                  {item}
                </label>
              )
            })}
          </div>
        </div>
      )}
    </div>
  )
}

/* ── Checkbox group (inline multi-select for small fixed option sets) ─────── */
function CheckboxGroup({ label, items, selected, setSelected, color, vertical }) {
  if (!items || items.length === 0) return (
    <div>
      <div style={{ fontSize: 9, fontWeight: 700, color: color || C.textSub, letterSpacing: '.05em', marginBottom: 4 }}>{label}</div>
      <div style={{ fontSize: 9, color: C.textMuted, fontStyle: 'italic' }}>— no options —</div>
    </div>
  )
  const toggle = (item) =>
    setSelected(prev => prev.includes(item) ? prev.filter(x => x !== item) : [...prev, item])
  const allSel = items.length > 0 && items.every(i => selected.includes(i))
  return (
    <div>
      <div style={{ display: 'flex', alignItems: 'center', gap: 6, marginBottom: 5 }}>
        <div style={{ fontSize: 9, fontWeight: 700, color: color || C.textSub, letterSpacing: '.05em' }}>{label}</div>
        {selected.length > 0 && (
          <span style={{ fontSize: 8, fontWeight: 700, color: '#fff', background: color || C.primary,
            padding: '1px 5px', borderRadius: 3 }}>
            {selected.length}
          </span>
        )}
        {selected.length > 0 && (
          <button onClick={() => setSelected([])}
            style={{ fontSize: 8, color: C.red, background: 'none', border: 'none', cursor: 'pointer', padding: 0, lineHeight: 1 }}>
            clear
          </button>
        )}
        {!allSel && items.length > 1 && (
          <button onClick={() => setSelected(items)}
            style={{ fontSize: 8, color: C.primary, background: 'none', border: 'none', cursor: 'pointer', padding: 0, lineHeight: 1 }}>
            all
          </button>
        )}
      </div>
      <div style={{ display: 'flex', flexDirection: vertical ? 'column' : 'row', flexWrap: vertical ? 'nowrap' : 'wrap', gap: vertical ? 3 : '4px 10px' }}>
        {items.map(item => {
          const checked = selected.includes(item)
          return (
            <label key={item} style={{
              display: 'flex', alignItems: 'center', gap: 4,
              cursor: 'pointer', userSelect: 'none',
              fontSize: 10, fontWeight: checked ? 700 : 400,
              color: checked ? (color || C.primary) : C.text,
            }}>
              <input type="checkbox" checked={checked} onChange={() => toggle(item)}
                style={{ accentColor: color || C.primary, width: 11, height: 11, cursor: 'pointer' }}/>
              {item}
            </label>
          )
        })}
      </div>
    </div>
  )
}

/* ── Presentational helpers (defined once, outside the page component) ───── */
function KpiTile({ icon: Icon, label, value, accent, sub, onClick }) {
  const clickable = typeof onClick === 'function'
  return (
    <div onClick={onClick} title={clickable ? 'Click for details' : undefined}
      style={{
        background: '#fff', border: '1px solid #e2e8f0', borderRadius: 7,
        padding: '5px 8px 5px 11px', display: 'flex', alignItems: 'center', gap: 6,
        boxShadow: '0 1px 2px rgba(0,0,0,0.03)', position: 'relative', overflow: 'hidden', minHeight: 40,
        cursor: clickable ? 'pointer' : 'default',
        transition: 'box-shadow .15s, transform .1s',
      }}
      onMouseEnter={clickable ? (e) => { e.currentTarget.style.boxShadow = '0 2px 6px rgba(0,0,0,0.08)' } : undefined}
      onMouseLeave={clickable ? (e) => { e.currentTarget.style.boxShadow = '0 1px 2px rgba(0,0,0,0.03)' } : undefined}>
      <div style={{ position: 'absolute', top: 0, left: 0, width: 3, bottom: 0, background: accent }}/>
      {Icon && <Icon size={13} color={accent} style={{ flexShrink: 0 }}/>}
      <div style={{ display: 'flex', flexDirection: 'column', flex: 1, minWidth: 0, lineHeight: 1.15 }}>
        <div style={{ fontSize: 8, fontWeight: 700, color: C.textSub, letterSpacing: '.04em', whiteSpace: 'nowrap' }}>
          {(label || '').toUpperCase()}
        </div>
        {sub && <div style={{ fontSize: 8, color: C.textMuted, whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>{sub}</div>}
      </div>
      <div style={{ fontSize: 15, fontWeight: 800, color: accent, fontVariantNumeric: 'tabular-nums', lineHeight: 1, whiteSpace: 'nowrap', flexShrink: 0 }}>
        {(value ?? 0).toLocaleString()}
      </div>
    </div>
  )
}

function InsightTile({ label, value, accent }) {
  return (
    <div style={{ background: '#fff', border: '1px solid #f1f5f9', borderRadius: 8, padding: '6px 10px' }}>
      <div style={{ fontSize: 8, fontWeight: 700, color: C.textSub, letterSpacing: '.04em' }}>{(label || '').toUpperCase()}</div>
      <div style={{ fontSize: 14, fontWeight: 700, color: accent || C.text, marginTop: 1, fontVariantNumeric: 'tabular-nums' }}>
        {(value ?? 0).toLocaleString()}
      </div>
    </div>
  )
}

function RankSelector({ dir, setDir, n, setN }) {
  return (
    <div style={{ display: 'flex', alignItems: 'center', gap: 4 }}>
      <div style={{ display: 'flex', borderRadius: 4, overflow: 'hidden', border: '1px solid #e2e8f0' }}>
        {['top', 'bottom'].map(v => (
          <button key={v} onClick={() => setDir(v)}
            style={{
              fontSize: 9, fontWeight: 700, padding: '2px 8px', cursor: 'pointer',
              border: 'none', textTransform: 'uppercase', letterSpacing: '.04em',
              background: dir === v ? '#1f2937' : '#fff',
              color: dir === v ? '#fff' : '#64748b',
            }}>
            {v}
          </button>
        ))}
      </div>
      <select value={n} onChange={e => setN(parseInt(e.target.value, 10))}
        style={{
          height: 22, fontSize: 10, fontWeight: 600, borderRadius: 4,
          border: '1px solid #e2e8f0', padding: '0 4px', background: '#fff', cursor: 'pointer',
        }}>
        {[5, 10, 15, 20, 30, 50].map(x => <option key={x} value={x}>{x}</option>)}
      </select>
    </div>
  )
}

function ChartCard({ title, subtitle, right, children }) {
  const [fs, setFs] = useState(false)
  const NORMAL_H = 240
  const FS_H = 'calc(80vh - 100px)'
  const body = typeof children === 'function' ? children(NORMAL_H) : children
  const fsBody = typeof children === 'function' ? children(FS_H) : children

  React.useEffect(() => {
    if (!fs) return
    const onKey = (e) => { if (e.key === 'Escape') setFs(false) }
    document.addEventListener('keydown', onKey)
    return () => document.removeEventListener('keydown', onKey)
  }, [fs])

  return (
    <>
      {fs && (
        <div onClick={() => setFs(false)}
          style={{ position: 'fixed', inset: 0, background: 'rgba(15,23,42,0.55)', display: 'flex', alignItems: 'center', justifyContent: 'center', zIndex: 2000 }}>
          <div onClick={e => e.stopPropagation()}
            style={{ background: '#fff', borderRadius: 12, width: '90vw', maxHeight: '90vh', display: 'flex', flexDirection: 'column', boxShadow: '0 20px 60px rgba(0,0,0,0.3)', overflow: 'hidden' }}>
            <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', padding: '10px 16px', borderBottom: '1px solid #e2e8f0', flexShrink: 0 }}>
              <div>
                <div style={{ fontWeight: 700, fontSize: 13, color: C.text }}>{title}</div>
                {subtitle && <div style={{ fontSize: 10, color: C.textMuted, marginTop: 1 }}>{subtitle}</div>}
              </div>
              <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                {right}
                <button onClick={() => setFs(false)} style={{ background: 'transparent', border: 'none', cursor: 'pointer', padding: 4, color: C.textSub }}><X size={16}/></button>
              </div>
            </div>
            <div style={{ flex: 1, padding: 16, minHeight: 0 }}>{fsBody}</div>
          </div>
        </div>
      )}
      <div style={{ background: '#fff', borderRadius: 10, border: '1px solid #e5e7eb', padding: 12, boxShadow: '0 1px 3px rgba(0,0,0,0.03)' }}>
        <div style={{ marginBottom: 8, display: 'flex', justifyContent: 'space-between', alignItems: 'flex-end' }}>
          <div>
            <div style={{ fontWeight: 700, fontSize: 12, color: C.text }}>{title}</div>
            {subtitle && <div style={{ fontSize: 9, color: C.textMuted, marginTop: 1 }}>{subtitle}</div>}
          </div>
          <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
            {right}
            <button onClick={() => setFs(true)} title="Fullscreen" style={{ background: 'transparent', border: 'none', cursor: 'pointer', padding: 2, color: C.textMuted, lineHeight: 0 }}><Maximize2 size={12}/></button>
          </div>
        </div>
        {body}
      </div>
    </>
  )
}

function ParamGroup({ title, color, children }) {
  return (
    <div style={{ borderLeft: `3px solid ${color}`, paddingLeft: 10 }}>
      <div style={{ fontSize: 9, fontWeight: 700, color, letterSpacing: '.05em', marginBottom: 6 }}>{title.toUpperCase()}</div>
      <div style={{ display: 'flex', flexDirection: 'column', gap: 5 }}>{children}</div>
    </div>
  )
}

function ParamInput({ label, value, setter, step, hint, tip, min }) {
  return (
    <div style={{ display: 'grid', gridTemplateColumns: '78px 60px 1fr', alignItems: 'center', gap: 4 }} title={tip}>
      <span style={{ fontSize: 10, color: C.textSub }}>{label}</span>
      <input type="number" step={step} min={min} value={value} onChange={e => setter(e.target.value)}
        style={{ height: 24, fontSize: 11, fontWeight: 700, textAlign: 'center', borderRadius: 4,
          border: '1px solid #e2e8f0', background: '#f8fafc', padding: '0 4px', width: '100%', boxSizing: 'border-box' }}/>
      <span style={{ fontSize: 9, color: C.textMuted }}>{hint}</span>
    </div>
  )
}

function SelectRow({ label, value, setter, options, hint, tip }) {
  return (
    <div style={{ display: 'grid', gridTemplateColumns: '78px 1fr 1fr', alignItems: 'center', gap: 4 }} title={tip}>
      <span style={{ fontSize: 10, color: C.textSub }}>{label}</span>
      <select value={value} onChange={e => setter(e.target.value)}
        style={{ height: 24, fontSize: 11, fontWeight: 700, textAlign: 'center', borderRadius: 4,
          border: '1px solid #e2e8f0', background: '#f8fafc', padding: '0 4px', width: '100%', boxSizing: 'border-box', cursor: 'pointer' }}>
        {options.map(o => <option key={o.value} value={o.value}>{o.label}</option>)}
      </select>
      <span style={{ fontSize: 9, color: C.textMuted }}>{hint}</span>
    </div>
  )
}

function ToggleRow({ checked, setChecked, label, color, hint }) {
  return (
    <div onClick={() => setChecked(c => !c)} title={hint}
      style={{ display: 'flex', alignItems: 'center', gap: 6, cursor: 'pointer', userSelect: 'none', padding: '2px 0' }}>
      <div style={{ width: 14, height: 14, borderRadius: 3, flexShrink: 0,
        border: `2px solid ${checked ? color : C.textMuted}`,
        background: checked ? color : 'transparent',
        display: 'flex', alignItems: 'center', justifyContent: 'center' }}>
        {checked && <span style={{ color: '#fff', fontSize: 9, fontWeight: 800, lineHeight: 1 }}>✓</span>}
      </div>
      <span style={{ fontSize: 10, color: checked ? color : C.textSub, fontWeight: checked ? 700 : 500 }}>{label}</span>
    </div>
  )
}

/* ── Run-date field ────────────────────────────────────────────────────
   Native <input type=date> for selection, but the box DISPLAYS the value in
   dd-mmm-yy ddd format (e.g. "17-Jul-26 Fri") INSIDE the field — not as a
   caption below. The native input is overlaid at 1×1/opacity 0 as the value
   holder + calendar source; clicking the box opens the picker via
   showPicker(). Empty picking date shows a muted placeholder. */
function fmtRunDate(iso) {
  if (!iso) return ''
  const [y, m, d] = String(iso).split('-').map(Number)
  if (!y || !m || !d) return ''
  const dt = new Date(y, m - 1, d)
  const mon = ['Jan','Feb','Mar','Apr','May','Jun','Jul','Aug','Sep','Oct','Nov','Dec'][dt.getMonth()]
  const wd  = ['Sun','Mon','Tue','Wed','Thu','Fri','Sat'][dt.getDay()]
  return `${String(d).padStart(2,'0')}-${mon}-${String(y).slice(-2)} ${wd}`
}

function RunDateField({ label, value, setValue, required, hint }) {
  const ref = useRef(null)
  const openPicker = () => {
    const el = ref.current
    if (!el) return
    try { if (el.showPicker) el.showPicker(); else el.focus() } catch { el.focus() }
  }
  return (
    <div style={{ background: C.card, border: `1px solid ${C.cardBorder}`, borderRadius: 8, padding: 12 }}>
      <div style={{ fontSize: 11, fontWeight: 700, color: C.text, marginBottom: 4, display: 'flex', alignItems: 'center', gap: 4 }}>
        {label}{required && <span style={{ color: C.red }}>*</span>}
      </div>
      <div onClick={openPicker}
        style={{ position: 'relative', display: 'flex', alignItems: 'center', justifyContent: 'space-between',
                 height: 34, boxSizing: 'border-box', padding: '0 8px', borderRadius: 6, cursor: 'pointer',
                 background: C.inputBg, border: `1px solid ${value ? C.inputBorder : C.red}` }}>
        <span style={{ fontSize: 12, fontWeight: 700, fontFamily: 'monospace', color: value ? C.text : C.textMuted }}>
          {value ? fmtRunDate(value) : 'dd-mmm-yy'}
        </span>
        <Calendar size={13} color={C.textSub} style={{ flexShrink: 0 }}/>
        <input ref={ref} type="date" value={value} onChange={e => setValue(e.target.value)} tabIndex={-1}
          style={{ position: 'absolute', right: 0, bottom: 0, width: 1, height: 1, opacity: 0,
                   pointerEvents: 'none', border: 'none', padding: 0, margin: 0 }}/>
      </div>
      {hint && <div style={{ fontSize: 9, color: C.textMuted, marginTop: 4 }}>{hint}</div>}
    </div>
  )
}

/* ── Collapsible section shell ─────────────────────────────────────────
   Heavy panels (KPI tiles, run setup, tunables, charts) can be hidden by
   the user; the choice persists per browser via localStorage. */
const SECTIONS_LS_KEY = 'ars_listing_hidden_sections'
function loadHiddenSections() {
  try {
    const saved = JSON.parse(localStorage.getItem(SECTIONS_LS_KEY))
    if (saved && typeof saved === 'object') return saved
  } catch { /* corrupt state → fall through to default */ }
  return { insights: true } // charts are heavy — collapsed until first requested
}

function Section({ id, title, icon: Icon, badge, hidden, onToggle, children }) {
  return (
    <div style={{ background: C.card, border: `1px solid ${C.cardBorder}`,
      borderRadius: 10, boxShadow: '0 1px 3px rgba(0,0,0,0.04)' }}>
      <button onClick={() => onToggle(id)}
        title={hidden ? `Show ${title}` : `Hide ${title}`}
        style={{ width: '100%', display: 'flex', alignItems: 'center', gap: 6,
          padding: '7px 12px', background: 'transparent', border: 'none',
          cursor: 'pointer', textAlign: 'left' }}>
        {Icon && <Icon size={12} color={C.primary}/>}
        <span style={{ fontSize: 10, fontWeight: 800, letterSpacing: '.06em',
          color: C.textSub, textTransform: 'uppercase' }}>{title}</span>
        {badge != null && (
          <span style={{ fontSize: 9, fontWeight: 700, color: C.textMuted,
            background: '#f1f5f9', padding: '1px 6px', borderRadius: 8 }}>{badge}</span>
        )}
        <span style={{ flex: 1, height: 1, background: '#f1f5f9' }}/>
        {hidden && <span style={{ fontSize: 9, color: C.textMuted }}>hidden</span>}
        {hidden ? <ChevronDown size={13} color={C.textMuted}/> : <ChevronUp size={13} color={C.textMuted}/>}
      </button>
      {!hidden && (
        <div style={{ padding: '0 10px 10px', display: 'flex', flexDirection: 'column', gap: 10 }}>
          {children}
        </div>
      )}
    </div>
  )
}

const pillStyle = (color) => ({
  fontSize: 9, fontWeight: 700, color, background: `${color}15`, padding: '2px 8px', borderRadius: 4,
  border: `1px solid ${color}40`, display: 'inline-flex', alignItems: 'center', gap: 4,
})

const statusPillStyle = (status) => {
  const s = (status || '').toUpperCase()
  const color = s.includes('FAIL') || s.includes('ERROR') || s.includes('REJECT') ? '#dc2626'
    : s.includes('SUCCESS') || s.includes('ALLOC') || s.includes('DONE') || s.includes('OK') ? '#059669'
    : s.includes('PEND') || s.includes('PARTIAL') ? '#d97706'
    : '#64748b'
  return pillStyle(color)
}

export default function ListingPage() {
  const navigate = useNavigate()
  const can = useAuthStore(s => s.can)
  const canRun = can(LISTING_PAGE, 'RUN')
  const canApprove = can(LISTING_PAGE, 'APPROVE')
  const canExport = can(LISTING_PAGE, 'EXPORT')
  const canEditSettings = can(LISTING_PAGE, 'EDIT')   // MIX factor per category
  const canSlotBoard = can('PAGE_SLOT_BOARD', 'VIEW')  // slot strip under Insights → Reports › Slot Board
  const [hiddenSections, setHiddenSections] = useState(loadHiddenSections)
  const toggleSection = useCallback((id) => {
    setHiddenSections(prev => {
      const next = { ...prev, [id]: !prev[id] }
      try { localStorage.setItem(SECTIONS_LS_KEY, JSON.stringify(next)) } catch { /* private mode */ }
      return next
    })
  }, [])
  const [config, setConfig] = useState(null)
  const [loading, setLoading] = useState(false)
  const [generating, setGenerating] = useState(false)
  const [paused, setPaused] = useState(false)
  const abortRef = useRef(null)
  const [summary, setSummary] = useState(null)
  const [preview, setPreview] = useState(null)
  const [previewPage, setPreviewPage] = useState(1)
  const [previewPageSize, setPreviewPageSize] = useState(100)
  const [globalSearch, setGlobalSearch] = useState('')
  const [previewTable, setPreviewTable] = useState('working') // 'working' | 'listing' | 'alloc'

  // Column filters for preview (key = column name, value = filter text)
  const [colFilters, setColFilters] = useState({})

  // Generate settings
  const [rdcMode, setRdcMode] = useState('all')
  const [crossFrom, setCrossFrom] = useState([])
  // Central RDC Pool (spec v1.5 FS-RDC-06). Read only when rdcMode==='all'
  // AND the ALC_RDC_CENTRAL_POOL switch is active; Own/Cross ignore both.
  const [rdcSplitPolicy, setRdcSplitPolicy] = useState('SINGLE_PREFERRED')
  const [rdcMaxSplit, setRdcMaxSplit] = useState(2)
  const [rdcSplitSummary, setRdcSplitSummary] = useState(null)
  const [selectedStores, setSelectedStores] = useState([])
  const [selectedMajCats, setSelectedMajCats] = useState([])
  const [selectedSsn, setSelectedSsn] = useState([])
  const [expandedChart, setExpandedChart] = useState(null) // 'ssn' | 'div' | null

  const ssnOptions = useMemo(() =>
    [...new Set((config?.ssns || []).filter(Boolean))].sort()
  , [config?.ssns])
  const [runMode, setRunMode] = useState('listing') // 'listing' | 'full'
  // 'st_maj_rng' (default — 1 line per WERKS+MAJ_CAT+RNG_SEG)
  // 'st_maj'     (1 line per WERKS+MAJ_CAT)
  // 'each'       (no aggregation, keep every MIX line)
  const [mixMode, setMixMode] = useState('st_maj_rng')
  // MIX factor (option slot plan Phase 2): pieces a MIX slot holds vs a normal
  // option slot. Page value = default; MAJ_CATs may have their own (window below).
  const [mixFactor, setMixFactor] = useState(1.2)
  const [mixFactorOpen, setMixFactorOpen] = useState(false)
  // Size uplift (option slot plan Phase 4): one pass after the TBL step lifts a
  // design whose sizes cover 40–99 % of the store's size plan to its band's
  // "lift to" share, in the sizes it has, from pieces nobody else gets. Off = today.
  const [sizeUplift, setSizeUplift] = useState(false)
  const [sizeUpliftTypes, setSizeUpliftTypes] = useState(['TBL'])
  const [sizeUpliftBands, setSizeUpliftBands] = useState('0.4-0.6,0.6-0.8,0.8-1')
  const [sizeUpliftMax, setSizeUpliftMax] = useState(1.5)
  const [sizeUpliftOpen, setSizeUpliftOpen] = useState(false)
  // Open-slot fill (option slot plan point 6): when a wall's category need is used
  // up but it still has OPEN slots, one pass after the TBL step sends one display
  // round per open slot to the next-ranked new designs the need stopped. Off = today.
  const [slotFill, setSlotFill] = useState(false)
  const [slotFillMaxX, setSlotFillMaxX] = useState(1.5)        // pieces per design ≤ this × ACS_D (0 = full round)
  const [slotFillGridChecks, setSlotFillGridChecks] = useState(true)
  // Slot counter (option slot plan Phase 3) — REPORT ONLY: counts the slots of
  // every store × MAJ_CAT wall (before and after allocation) into Reports ›
  // Slot Board. Nothing it writes changes what ships. Off = no count.
  const [slotCounter, setSlotCounter] = useState(false)
  const [slotBasis, setSlotBasis] = useState('category')      // category | grids
  const [slotHalfFrom, setSlotHalfFrom] = useState(0)         // ½ slot from this share of ACS_D (0 = off)
  const [slotLiveRule, setSlotLiveRule] = useState('fill')    // fill | irod
  const [slotPlanZero, setSlotPlanZero] = useState('skip')    // skip | full (grids basis)
  const [slotOptionGrowth, setSlotOptionGrowth] = useState(false)
  const [slotTotals, setSlotTotals] = useState(null)          // the last run's slot count (Slot Board totals)
  // Configurable variables
  const [stockThresholdPct, setStockThresholdPct] = useState(0.6)   // OPT_TYPE threshold (60%)
  const [excessMultiplier, setExcessMultiplier] = useState(2.0)     // Excess = STK > X × OPT_MBQ
  const [holdDays, setHoldDays] = useState(0)                       // OPT_MBQ_WH hold days
  const [ageThreshold, setAgeThreshold] = useState(15)              // AGE < X → use PER_OPT_SALE
  const [reqWeight, setReqWeight] = useState(0.4)                   // Store ranking: req weight
  const [fillWeight, setFillWeight] = useState(0.6)                 // Store ranking: fill weight
  // Secondary-grid dispatch cap toggle (default ON). Main pass enforces
  // cap = 130% on every Secondary grid.
  const [applySecCapInNormal, setApplySecCapInNormal] = useState(true)
  const [defaultAcsD, setDefaultAcsD] = useState(18)              // Default ACS_D fallback
  const [enableMinSize, setEnableMinSize] = useState(false)        // Toggle min size check
  const [minSizeCount, setMinSizeCount] = useState(3)             // Min sizes for TBL listing
  // R07 size-coverage gate. Independent of stockThresholdPct (which only drives
  // OPT_TYPE classification). Default 0.6 preserves prior behavior — pre-split,
  // R07 silently shared stockThresholdPct.
  const [sizeThreshold, setSizeThreshold] = useState(0.6)
  // Size CONT% cap (R07_SIZE_CONT_LIVE): skip a new option (TBL) whose sizes
  // still in the warehouse at its turn cover less than this share of the
  // store's size curve for the MAJ_CAT (its own plan, else CO). 0 = off;
  // starts at 0.4 (user, 2026-11-10).
  const [sizeContThreshold, setSizeContThreshold] = useState(0.4)
  // TBL size check — one at a time (user, 2026-11-10): 'CONT' = Size CONT %
  // only, 'COUNT' = the size count checks only (Size Cov % / Min sizes, and
  // the listing's TBL_SIZE_LT_60). The other check's numbers stay saved.
  const [tblSizeCheck, setTblSizeCheck] = useState('CONT')
  // PRI_CT%>=100 gate applied per opt_type (TBL always on). Off = allow
  // RL/TBC to list/allocate even if primary grid coverage is below 100%.
  const [priCheckRL, setPriCheckRL]   = useState(false)
  const [priCheckTBC, setPriCheckTBC] = useState(false)
  // MBQ cap — active only when the corresponding PRI gate is OFF (unchecked).
  // Prevents over-allocation: total SHIP_QTY per store ≤ cap% of MJ_MBQ.
  // TBL has no MJ-cap (removed 2026-05-16) — bounded only by SZ_REQ.
  // Per-OPT_TYPE dispatch caps (Decision 4-B). Anchored to MJ_MBQ_ORIG on
  // the backend.  Defaults follow Grid MBQ Growth % automatically — these
  // state values are ONLY consulted when the corresponding PRI ≥ 100%
  // toggle is ON (the field surfaces inline next to that toggle).  TBL
  // has no PRI toggle and always inherits growth %.
  const [rlMbqCapPct,  setRlMbqCapPct]  = useState(110)
  const [tbcMbqCapPct, setTbcMbqCapPct] = useState(110)
  // Dispatch mode for RL and TBC when an OPT's total_need exceeds its
  // werks_cap. Single user-facing knob — sent to backend as both
  // rl_dispatch_mode and tbc_dispatch_mode (the engine keeps them separate
  // for direct-API flexibility, but the UI ties them together).
  //   SCALED   — round-then-shave; OPT ships partial up to werks_cap.
  //   COMPLETE — all-or-skip; werks_cap passes to next OPT in band.
  const [dispatchMode, setDispatchMode] = useState('COMPLETE')
  // MAJ_CAT need check (mj_need_basis, 2026-11-12). What the MAJ_CAT need left
  // is compared with in listing R09, store-broken, the MAJ_CAT PRI check and
  // the TBL gate:
  //   DISPLAY  — half the option's display (ACS_D; TBL gate: half OPT_MBQ). Default, as before.
  //   OPT_NEED — half the option's own need: send when need ≤ 2 × MAJ_CAT need left.
  const [mjNeedBasis, setMjNeedBasis] = useState('DISPLAY')
  // CONT fallback for SZ_APPLICABLE='N' MAJ_CATs. Always fills so Σ CONT = 1
  // per OPT (never leave 100% unallocated). Two options exposed in the UI:
  //   P3_FNL_Q   — 'Based on Stock' — CONT proportional to FNL_Q per size
  //   P4_UNIFORM — 'Uniform 1/N'    — CONT equal across sizes (default)
  // Both renormalize to Σ=1 per OPT. Only affects MAJ_CATs where
  // ARS_GRID_HIERARCHY.SZ_APPLICABLE='N'. Y MAJ_CATs are never touched
  // (2026-07-02 spec still holds — missing sizes stay at 0).
  const [contFallbackMode, setContFallbackMode] = useState('P4_UNIFORM')
  // Fresh/GRT pool selection. Defaults to FRESH (the everyday run); one MSA
  // carries per-SLOC columns and the run allocates only from SLOCs classified
  // as the chosen type in ARS_SLOC_SETTINGS (typed pool, FSD FS-02).
  const [allocType, setAllocType] = useState('FRESH')
  // Run dates (information-only, 2026-07-18). Stamped onto every allocation
  // output row (ARS_ALLOC_WORKING → PARKED → HISTORY); never used in any
  // stock/allocation calculation. Stock consider date is MANDATORY and
  // defaults to D-1 (yesterday, IST date); picking date is OPTIONAL/blank.
  const _yesterdayISO = () => todayIst(Date.now() - 86400000)
  const [stockConsiderDt, setStockConsiderDt] = useState(_yesterdayISO)
  const [pickingDt, setPickingDt] = useState('')
  // Auto-load Select Store from the BDC schedule (ARS_STORE_BDC_SCHEDULE)
  // whenever the Picking Date changes — same source the Reconciliation
  // "Generate BDC" uses (get_stores_for_date, maps the date's weekday to the
  // Mon–Sat columns). Sunday / no schedule → clears the selection. Only codes
  // present in the current run config are kept. Blank picking date → no-op
  // (so the initial page load never clobbers a manual selection).
  useEffect(() => {
    if (!pickingDt) return
    let cancelled = false
    ;(async () => {
      try {
        const { data } = await pendAlcAPI.scheduleStoresFor(pickingDt)
        if (cancelled) return
        const d = data?.data || data || {}
        const sched = Array.isArray(d.stores) ? d.stores : []
        const wd = d.weekday || ''
        if (!sched.length) {
          setSelectedStores([])
          toast(`No stores scheduled for ${fmtRunDate(pickingDt)}${wd ? ` (${wd})` : ''} in the BDC schedule.`, { icon: '⚠️' })
          return
        }
        const avail = new Set(config?.stores || [])
        const valid = sched.filter(s => avail.has(s))
        const dropped = sched.length - valid.length
        setSelectedStores(valid)
        toast.success(
          `Loaded ${valid.length} store(s) scheduled for ${wd} ${fmtRunDate(pickingDt)}` +
          (dropped > 0 ? ` (${dropped} not in this run config, skipped)` : '')
        )
      } catch (e) {
        if (!cancelled) toast.error('Failed to load scheduled stores for the picking date.')
      }
    })()
    return () => { cancelled = true }
  }, [pickingDt, config?.stores])
  // TBL hold *suppression* toggles (FSD FS-05/FS-06) — uniform semantics:
  // unchecked = hold applied (default, current prod); checked = skip hold, so
  // the row ships like RL/TBC (OPT_MBQ_WH = OPT_MBQ, HOLD_QTY = 0).
  // NOTE: backend contract is apply_hold_seg_* (true = hold); the payload
  // inverts these skip_* flags so the engine side is unchanged.
  // Initial state matches the default pool (FRESH) via the pool→hold mapping
  // below (2026-07-18) so a fresh page load is already consistent and the
  // user can't miss a Hold Control selection: FRESH ⇒ skip hold on UPC + GM
  // (APP off); GRT ⇒ skip hold on all three. Still fully editable.
  const [skipHoldUPC, setSkipHoldUPC] = useState(true)
  const [skipHoldSegApp, setSkipHoldSegApp] = useState(false)
  const [skipHoldSegGm, setSkipHoldSegGm] = useState(true)
  // MJ_MBQ growth headroom (Allocation Gate).  Slider value applies only
  // when mbqGrowthUseDefault is OFF.  Checked = force 100% (strict cap).
  // Unchecked = scale MJ_MBQ → MJ_MBQ_REV by this %, then MJ_REQ_REV is
  // re-derived from the scaled MBQ.
  const [mjReqGrowthPct, setMjReqGrowthPct] = useState(110)
  const [mbqGrowthUseDefault, setMbqGrowthUseDefault] = useState(true)
  // Parking mode: false (default) = single-parked (block new runs while a
  // session is awaiting review); true = multi-parked (stack snapshots).
  const [allowMultiParked, setAllowMultiParked] = useState(false)
  const [previewExpanded, setPreviewExpanded] = useState(false)
  const [majCatModalOpen, setMajCatModalOpen] = useState(false)
  const [storeModalOpen, setStoreModalOpen] = useState(false)
  const [mcFilter, setMcFilter]   = useState('')
  const [mcSortCol, setMcSortCol] = useState('totalAlloc')
  const [mcSortDir, setMcSortDir] = useState('desc')
  // Store-wise drill-down from the MAJ_CAT modal: maj_cat + (optional) rdc.
  const [storeDrillOpen,     setStoreDrillOpen]     = useState(false)
  const [storeDrillMajCat,   setStoreDrillMajCat]   = useState('')
  const [storeDrillRdc,      setStoreDrillRdc]      = useState(null)
  const [storeDrillData,     setStoreDrillData]     = useState([])
  const [storeDrillLoading,  setStoreDrillLoading]  = useState(false)
  const [storeDrillSortCol,  setStoreDrillSortCol]  = useState('alloc_qty')
  const [storeDrillSortDir,  setStoreDrillSortDir]  = useState('desc')

  // ── Per-cell calc popover (Phase 1B) ─────────────────────────────────
  // Anchored panel showing the formula + values for the metric clicked.
  // calcPopover = { metric, mc, rdc, cell, anchor: {x,y}, sloc?: [...] }
  const [calcPopover, setCalcPopover] = useState(null)

  // ── OPT-wise drill modal (Phase 2) ───────────────────────────────────
  // Triggered when the user clicks the MAJ_CAT name (or an aggregate
  // cell) — shows one row per (WERKS, GEN_ART_NUMBER, CLR).
  const [optModalOpen,     setOptModalOpen]     = useState(false)
  const [optModalMajCat,   setOptModalMajCat]   = useState('')
  const [optModalRdc,      setOptModalRdc]      = useState(null)
  const [optModalWerks,    setOptModalWerks]    = useState(null)
  const [optModalData,     setOptModalData]     = useState([])
  const [optModalLoading,  setOptModalLoading]  = useState(false)
  const [optModalSortCol,  setOptModalSortCol]  = useState('OPT_PRIORITY_RANK')
  const [optModalSortDir,  setOptModalSortDir]  = useState('asc')

  // ── VAR_ART-wise drill modal (Phase 2) ───────────────────────────────
  // Triggered when the user clicks an OPT row in the OPT modal — shows
  // one row per (VAR_ART, SZ) for that OPT.
  const [varModalOpen,    setVarModalOpen]    = useState(false)
  const [varModalCtx,     setVarModalCtx]     = useState(null)   // { mc, werks, gen_art, clr, rdc }
  const [varModalData,    setVarModalData]    = useState([])
  const [varModalLoading, setVarModalLoading] = useState(false)
  const [varModalSortCol, setVarModalSortCol] = useState('SZ')
  const [varModalSortDir, setVarModalSortDir] = useState('asc')

  // Drill stack — single source of truth for current drill level within
  // the MAJ_CAT modal. The same modal frame swaps content based on the
  // current entry; user navigates back via the Back button (popDrill).
  //   null                                       → MAJ_CAT root view
  //   { view: 'store', mc, rdc }                 → store-wise table
  //   { view: 'opt',   mc, rdc, werks }          → OPT-wise table
  //   { view: 'var',   mc, rdc, werks, gen_art,
  //                    clr, opt }                → VAR_ART × SZ table
  const [drill, setDrill] = useState(null)

  // Pop one level off the drill (back navigation). At root → no-op
  // (close button is what exits the modal entirely).
  const popDrill = () => {
    setDrill(d => {
      if (!d) return null
      if (d.view === 'var')
        return { view: 'opt', mc: d.mc, rdc: d.rdc, werks: d.werks }
      if (d.view === 'opt')
        return { view: 'store', mc: d.mc, rdc: d.rdc }
      return null
    })
  }

  // Store-wise drill — sets drill state and fires the data fetch.
  // Called from MAJ_CAT row name click. rdc=null means all RDCs.
  const openStoreDrillNew = (mc, rdc) => {
    setStoreDrillMajCat(mc)
    setStoreDrillRdc(rdc || null)
    setStoreDrillData([])
    setStoreDrillLoading(true)
    setDrill({ view: 'store', mc, rdc: rdc || null })
    setMajCatModalOpen(true)
    listingAPI.storeByMajCat(mc, rdc || undefined)
      .then(res => setStoreDrillData(res?.data?.data || []))
      .catch(() => setStoreDrillData([]))
      .finally(() => setStoreDrillLoading(false))
  }

  // OPT-wise drill — accepts an optional `werks` so the store-drill view
  // can pass through to a per-store OPT view. mc/rdc/werks may be null.
  const openOptModal = (mc, rdc, werks) => {
    setOptModalMajCat(mc)
    setOptModalRdc(rdc || null)
    setOptModalWerks(werks || null)
    setOptModalData([])
    setOptModalLoading(true)
    setDrill({ view: 'opt', mc, rdc: rdc || null, werks: werks || null })
    listingAPI.optSummary(mc, rdc || undefined, werks || undefined)
      .then(res => setOptModalData(res?.data?.data || []))
      .catch(() => setOptModalData([]))
      .finally(() => setOptModalLoading(false))
  }

  // VAR_ART × SZ drill — fired from an OPT row click. Filters to that
  // specific store + OPT.
  const openVarDrill = (mc, werks, genArt, clr, rdc, opt) => {
    setVarModalCtx({ mc, werks, gen_art: genArt, clr: clr || '', rdc: rdc || null, opt })
    setVarModalData([])
    setVarModalLoading(true)
    setDrill({ view: 'var', mc, rdc: rdc || null, werks, gen_art: genArt, clr: clr || '', opt })
    listingAPI.varSummary(mc, werks, genArt, clr || '', rdc || undefined)
      .then(res => setVarModalData(res?.data?.data || []))
      .catch(() => setVarModalData([]))
      .finally(() => setVarModalLoading(false))
  }

  // ── Parallel allocation (Part 8) ─────────────────────────────────────
  // per_opt is the ONLY allocation engine (2026-07-10 removal — see
  // backend/app/docs/REMOVAL_PLAN_PER_OPT_ONLY.md). The Pandas/Sequential
  // mode radios and the Order A/B selector were removed with it; the
  // payload sends allocation_mode='per_opt' explicitly and the backend
  // hard-400s on anything else.
  const [allocOtFilter, setAllocOtFilter]   = useState('all')   // 'all' | 'rl' | 'rl_tbc'
  // Default 4 (not 8) — on Azure SQL with a small SKU, 8 workers cause
  // 'generic waitable object' deadlocks (tempdb metadata + memory-grant
  // contention) that retry_on_deadlock has to absorb. 4 is the sweet spot:
  // Stage C ~30 min instead of ~20 min, but near-zero deadlocks. Power
  // users on bigger SQL SKUs can still bump to 8 manually.
  const [parallelWorkers, setParallelWorkers] = useState(4)               // 2..8
  // Writer-queue mode (Pattern A): routes all DB writes through ONE thread
  // to eliminate the 4–8 worker deadlocks. null = use backend .env default;
  // true/false = per-run override from this toggle.
  const [useWriterQueue, setUseWriterQueue] = useState(true)
  const [allocBatchId, setAllocBatchId] = useState(null)
  const [allocProgress, setAllocProgress] = useState(null)
  const [allocFailed, setAllocFailed] = useState([])
  const [retryingFailed, setRetryingFailed] = useState(false)
  const allocPollRef = useRef(null)
  // Async-mode tracking: /listing/generate now returns immediately with a
  // session_id and the real work runs in a background thread. We poll the
  // session row to know when it flips from RUNNING to SUCCESS/FAILED.
  const [activeSessionId, setActiveSessionId] = useState(null)
  const [activeSession, setActiveSession] = useState(null)
  const sessionPollRef = useRef(null)

  // Hierarchy gap pre-flight check — surfaces MAJ_CATs in MSA that are
  // missing from ARS_GRID_HIERARCHY (or have NULL grid columns). Listing
  // joins against this table, so gaps cause those MAJ_CATs to drop out.
  const [hierGaps, setHierGaps] = useState(null)
  const [hierGapsDismissed, setHierGapsDismissed] = useState(false)
  const [hierGapsExpanded, setHierGapsExpanded] = useState(false)

  // Park-then-promote: list of sessions awaiting Approve/Reject.
  const [parkedRuns, setParkedRuns] = useState([])
  const [parkedExpanded, setParkedExpanded] = useState(false)
  const [parkedLoading, setParkedLoading] = useState(false)
  const [parkedDetailSid, setParkedDetailSid] = useState(null)
  const [parkedDetail, setParkedDetail] = useState(null)
  const [parkedDetailLoading, setParkedDetailLoading] = useState(false)
  const [parkedActionBusy, setParkedActionBusy] = useState(false)
  // Track which row/op is in flight so we can show "Approving…" / "Rejecting…"
  // on the right button instead of just dimming everything to 50%.
  const [parkedActionKind, setParkedActionKind] = useState(null)  // 'approve' | 'reject' | null
  const [parkedActionSid,  setParkedActionSid]  = useState(null)
  // 'alloc' = ARS_ALLOC_PARKED, 'listing' = ARS_LISTING_WORKING_PARKED.
  // Both tables move atomically on Approve/Reject; this just toggles which
  // rows the drawer is currently showing.
  const [parkedDetailWhich, setParkedDetailWhich] = useState('alloc')
  // The run open in the review drawer — its approve_block (R-08) turns the drawer's Approve off too.
  const parkedDetailRun = parkedRuns.find(r => r.session_id === parkedDetailSid) || null

  // Top-N chart selectors (top vs bottom + count) for stores & maj_cats
  const [storeRankDir, setStoreRankDir] = useState('top')      // 'top' | 'bottom'
  const [storeRankN,   setStoreRankN]   = useState(10)
  const [majcatRankDir, setMajcatRankDir] = useState('top')
  const [majcatRankN,   setMajcatRankN]   = useState(10)
  const [cancellingBatch, setCancellingBatch] = useState(false)
  // RDC stock-vs-alloc contribution chart — fetched on selectedMajCats change
  const [contribData, setContribData] = useState([])

  // ── Live: backend-detected active job + last-update ticker ──────────
  // activeJob is the server's view of any Python allocation run currently
  // in flight on the backend (regardless of who started it). Polled every
  // few seconds so the page picks up runs initiated outside this tab.
  const [activeJob, setActiveJob] = useState(null)
  const [lastUpdate, setLastUpdate] = useState(Date.now())
  // Re-render every second so "X sec ago" stays live without re-fetching.
  const [now, setNow] = useState(Date.now())
  const activeJobPollRef = useRef(null)

  // (Async/job/cancel facility removed — listing runs synchronously again)

  // loadConfig({ quiet: true }) suppresses the "Failed to load config" toast
  // — for background polls (active-job watcher, post-generate refresh) where
  // a transient backend timeout shouldn't spam the user. Only the initial
  // page-load call and explicit user refreshes pass quiet=false.
  const loadConfig = useCallback(async (opts = {}) => {
    const { quiet = false } = opts
    try {
      const { data } = await listingAPI.config({ quiet })
      setConfig(data.data)
      // Seed the sourcing controls from the business rules so the cockpit
      // shows the values a run would actually use.
      const rp = data.data?.rdc_pool
      if (rp) {
        if (rp.split_policy) setRdcSplitPolicy(rp.split_policy)
        if (rp.max_split) setRdcMaxSplit(Number(rp.max_split) || 2)
      }
      // Restore saved settings from DB
      const s = data.data?.settings
      if (s) {
        if (s.stock_threshold_pct) setStockThresholdPct(parseFloat(s.stock_threshold_pct))
        if (s.excess_multiplier) setExcessMultiplier(parseFloat(s.excess_multiplier))
        if (s.hold_days) setHoldDays(parseInt(s.hold_days, 10))
        if (s.age_threshold) setAgeThreshold(parseInt(s.age_threshold, 10))
        if (s.mix_mode) setMixMode(s.mix_mode)
        if (s.mix_factor) setMixFactor(parseFloat(s.mix_factor))
        if (s.slot_counter) setSlotCounter(s.slot_counter === 'true')
        if (s.slot_plan_basis) setSlotBasis(s.slot_plan_basis)
        if (s.slot_half_from != null) setSlotHalfFrom(parseFloat(s.slot_half_from) || 0)
        if (s.slot_live_rule) setSlotLiveRule(s.slot_live_rule)
        if (s.slot_plan_zero) setSlotPlanZero(s.slot_plan_zero)
        if (s.slot_option_growth) setSlotOptionGrowth(s.slot_option_growth === 'true')
        if (s.rdc_mode) setRdcMode(s.rdc_mode)
        if (s.run_mode) setRunMode(s.run_mode)
        if (s.req_weight) setReqWeight(parseFloat(s.req_weight))
        if (s.fill_weight) setFillWeight(parseFloat(s.fill_weight))
        if (s.apply_sec_cap_in_normal !== undefined)
          setApplySecCapInNormal(s.apply_sec_cap_in_normal === 'true' || s.apply_sec_cap_in_normal === true)
        if (s.default_acs_d) setDefaultAcsD(parseFloat(s.default_acs_d))
        if (s.min_size_count) setMinSizeCount(parseInt(s.min_size_count, 10))
        if (s.size_threshold) setSizeThreshold(parseFloat(s.size_threshold))
        if (s.size_cont_threshold !== undefined) setSizeContThreshold(parseFloat(s.size_cont_threshold) || 0)
        if (['CONT', 'COUNT'].includes(String(s.tbl_size_check || '').toUpperCase()))
          setTblSizeCheck(String(s.tbl_size_check).toUpperCase())
        if (s.pri_ct_check_rl !== undefined)
          setPriCheckRL(s.pri_ct_check_rl === 'true' || s.pri_ct_check_rl === true)
        if (s.pri_ct_check_tbc !== undefined)
          setPriCheckTBC(s.pri_ct_check_tbc === 'true' || s.pri_ct_check_tbc === true)
        if (s.rl_mbq_cap_pct !== undefined)  setRlMbqCapPct(parseFloat(s.rl_mbq_cap_pct) || 110)
        if (s.tbc_mbq_cap_pct !== undefined) setTbcMbqCapPct(parseFloat(s.tbc_mbq_cap_pct) || 110)
        // Dispatch mode is locked to COMPLETE (2026-07-17). SCALED was
        // disabled, so any stale saved value — including a legacy 'SCALED' —
        // is normalized to COMPLETE. The backend field_validator coerces it
        // too; this just keeps the (now single-option) radio consistent.
        setDispatchMode('COMPLETE')
        if (s.size_uplift !== undefined) setSizeUplift(s.size_uplift === 'true' || s.size_uplift === true)
        if (s.size_uplift_types) {
          const ts = String(s.size_uplift_types).toUpperCase().split(',').map(t => t.trim())
            .filter(t => ['RL', 'TBC', 'TBL'].includes(t))
          setSizeUpliftTypes(ts.length ? ts : ['TBL'])
        }
        if (s.size_uplift_bands) setSizeUpliftBands(String(s.size_uplift_bands))
        if (s.size_uplift_max_factor) setSizeUpliftMax(parseFloat(s.size_uplift_max_factor) || 1.5)
        if (s.slot_fill !== undefined) setSlotFill(s.slot_fill === 'true' || s.slot_fill === true)
        if (s.slot_fill_max_x !== undefined) {
          const v = parseFloat(s.slot_fill_max_x)
          setSlotFillMaxX(Number.isFinite(v) ? v : 1.5)
        }
        if (s.slot_fill_grid_checks !== undefined)
          setSlotFillGridChecks(!(s.slot_fill_grid_checks === 'false' || s.slot_fill_grid_checks === false))
        if (s.mj_need_basis !== undefined)
          setMjNeedBasis(String(s.mj_need_basis).toUpperCase() === 'OPT_NEED' ? 'OPT_NEED' : 'DISPLAY')
        if (s.mj_req_growth_pct !== undefined) {
          const v = parseFloat(s.mj_req_growth_pct) || 100
          // Reflect persisted value: 100 → use-default checked; >100 → unchecked + slider.
          setMjReqGrowthPct(v === 100 ? 110 : v)
          setMbqGrowthUseDefault(v === 100)
        }
        if (s.allow_multi_parked !== undefined)
          setAllowMultiParked(s.allow_multi_parked === 'true' || s.allow_multi_parked === true)
        if (s.cont_fallback_mode !== undefined) {
          const v = String(s.cont_fallback_mode).toUpperCase()
          // Legacy 'STRICT' persisted from earlier deploys is silently upgraded
          // to the new default so the UI never renders an un-selectable value.
          setContFallbackMode(v === 'P3_FNL_Q' ? 'P3_FNL_Q' : 'P4_UNIFORM')
        }
      }
    } catch {
      // Only toast for foreground (user-initiated) calls — the api.js
      // interceptor has already suppressed its own toast when quiet=true.
      if (!quiet) toast.error('Failed to load config')
    }
  }, [])

  const loadSummary = useCallback(async (opts = {}) => {
    const { quiet = false } = opts
    try {
      const { data } = await listingAPI.summary({ quiet })
      setSummary(data.data)
      if (canSlotBoard) {
        slotBoardAPI.totals().then(({ data: st }) => setSlotTotals(st?.data || null)).catch(() => setSlotTotals(null))
      }
      // Central RDC Pool post-run block (FS-RDC-06 §B8.4). Keyed on the
      // session, and empty for an Own/Cross run — BR-RDC-11 means those
      // produce no split rows, so the block simply does not render.
      const sid = data.data?.session_id || data.data?.last_session_id
      if (sid) {
        try {
          const { data: sp } = await listingAPI.rdcSplitSummary(sid, { quiet })
          setRdcSplitSummary(sp?.data?.central_pool ? sp.data : null)
        } catch { setRdcSplitSummary(null) }
      }
    } catch {}
  }, [canSlotBoard])

  const loadHierGaps = useCallback(async () => {
    try {
      const { data } = await gridBuilderAPI.hierarchyGaps()
      setHierGaps(data?.data || null)
    } catch {
      // non-fatal — endpoint may not exist on older backends
      setHierGaps(null)
    }
  }, [])

  // Park-then-promote loaders + actions.
  const loadParkedRuns = useCallback(async () => {
    setParkedLoading(true)
    try {
      const { data } = await listingAPI.parkedRuns(false)
      setParkedRuns(data?.runs || [])
    } catch {
      // network/permission failures are non-fatal here
    } finally {
      setParkedLoading(false)
    }
  }, [])

  const fetchParkedDetail = useCallback(async (sid, which) => {
    setParkedDetailLoading(true)
    try {
      const { data } = await listingAPI.parkedRunDetail(sid, {
        page: 1, page_size: 200, which,
      })
      setParkedDetail(data?.data || null)
    } catch {
      setParkedDetail(null)
    } finally {
      setParkedDetailLoading(false)
    }
  }, [])

  const openParkedDetail = useCallback(async (sid) => {
    setParkedDetailSid(sid)
    setParkedDetail(null)
    setParkedDetailWhich('alloc')
    fetchParkedDetail(sid, 'alloc')
  }, [fetchParkedDetail])

  const switchParkedDetailTab = useCallback((which) => {
    if (which === parkedDetailWhich) return
    setParkedDetailWhich(which)
    if (parkedDetailSid) fetchParkedDetail(parkedDetailSid, which)
  }, [parkedDetailWhich, parkedDetailSid, fetchParkedDetail])

  const closeParkedDetail = useCallback(() => {
    setParkedDetailSid(null)
    setParkedDetail(null)
    setParkedDetailWhich('alloc')
  }, [])

  // Poll a background approve job; resolves with the approve result, or with
  // { error } when it failed. The toast shows the step it is on.
  const followApproveJob = async (jobId, sid, toastId) => {
    const giveUpAt = Date.now() + 3 * 3600 * 1000
    for (;;) {
      if (Date.now() > giveUpAt) {
        return { error: `Still no result for the approve of ${sid} after 3 hours. Check Parked Runs and the Operations Log before trying again.` }
      }
      await new Promise(r => setTimeout(r, document.hidden ? 10000 : 3000))
      try {
        const { data: res } = await pendAlcAPI.asyncJobStatus(jobId)
        const j = res?.data || {}
        if (j.status === 'completed') return j.result || {}
        if (j.status === 'failed') return { error: j.error || 'Approve failed' }
        toast.loading(`Approving ${sid}: ${j.progress || 'working'}… You can leave this page; it carries on.`, { id: toastId })
      } catch { /* keep following — a poll can fail while the server is busy */ }
    }
  }

  const handleApproveParked = useCallback(async (sid) => {
    if (!sid) return
    if (!await confirmDialog({
      tone: 'warn',
      title: `Approve session ${sid}?`,
      body: 'The parked snapshots will move to history and be removed from the parked queue:',
      bullets: [
        'ARS_ALLOC_HISTORY',
        'ARS_LISTING_WORKING_HISTORY',
        'ARS_MSA_TOTAL_HISTORY',
        'ARS_ALLOC_RDC_SPLIT_HISTORY (All-RDC runs)',
        'ARS_LISTING_HISTORY (only when audit mode is OFF)',
      ],
      confirmLabel: 'Approve',
    })) return
    setParkedActionBusy(true)
    setParkedActionKind('approve')
    setParkedActionSid(sid)
    // Persistent loading toast so the user sees the op is in flight — these
    // can take several minutes on multi-million-row sessions.
    const toastId = toast.loading(
      `Approving ${sid}… writing PEND_ALC + promoting 6 tables to history. Don't close this tab.`
    )
    try {
      let { data } = await listingAPI.approveParked(sid)
      if (data?.async && data?.job_id) {
        // ALC_APPROVE_ASYNC: the server approves in the background; follow
        // its job (step + rows moved) until it ends, then report as before.
        data = await followApproveJob(data.job_id, sid, toastId)
      }
      toast.dismiss(toastId)
      if (data?.already_approved) {
        toast(`Session ${sid} was already approved`, { icon: 'ℹ️' })
      } else if (data?.error) {
        toast.error(data.error)
      } else {
        const by = data?.by_table || {}
        const total = (data?.approved_rows || 0).toLocaleString()
        const breakdown = Object.entries(by)
          .filter(([, n]) => (n || 0) > 0)
          .map(([k, n]) => `${k}: ${(n || 0).toLocaleString()}`)
          .join(', ')
        toast.success(
          breakdown
            ? `Approved ${total} rows → history (${breakdown})`
            : `Approved ${total} rows → history`
        )
      }
      closeParkedDetail()
      loadParkedRuns()
    } catch {
      // toast already shown by the response interceptor; dismiss the loader
      toast.dismiss(toastId)
    } finally {
      setParkedActionBusy(false)
      setParkedActionKind(null)
      setParkedActionSid(null)
    }
  }, [closeParkedDetail, loadParkedRuns])

  const handleRejectParked = useCallback(async (sid) => {
    if (!sid) return
    const note = await promptDialog({
      tone: 'danger',
      title: `Reject session ${sid}?`,
      body: 'Its parked rows are deleted from every parked table. Nothing moves to history.',
      input: { label: 'Note', optional: true },
      confirmLabel: 'Reject',
    })
    if (note === null) return  // user cancelled
    setParkedActionBusy(true)
    setParkedActionKind('reject')
    setParkedActionSid(sid)
    const toastId = toast.loading(
      `Rejecting ${sid}… deleting parked rows in chunks. Don't close this tab.`
    )
    try {
      const { data } = await listingAPI.rejectParked(sid, note)
      toast.dismiss(toastId)
      toast(
        `Rejected ${(data?.rejected_rows || 0).toLocaleString()} rows`,
        { icon: '🚫' }
      )
      closeParkedDetail()
      loadParkedRuns()
    } catch {
      // toast already shown
      toast.dismiss(toastId)
    } finally {
      setParkedActionBusy(false)
      setParkedActionKind(null)
      setParkedActionSid(null)
    }
  }, [closeParkedDetail, loadParkedRuns])

  useEffect(() => { loadConfig(); loadSummary(); loadParkedRuns(); loadHierGaps() }, [])

  // Auto-detect RDC(s) from selected stores via store_rdc_map
  const storeRdcMap = config?.store_rdc_map || {}
  const autoRdcs = [...new Set((selectedStores || []).map(s => storeRdcMap[s]).filter(Boolean))]
  const otherRdcs = (config?.rdcs || []).filter(r => !autoRdcs.includes(r))

  // Central RDC Pool defaults, straight from /listing/config.
  // RDC Scope is the ONLY control: `All RDCs` clubs the warehouses, `Own`
  // and `Cross` keep per-RDC pools. There is no second toggle.
  const rdcPool = config?.rdc_pool || {}
  const untaggedStores = Number(rdcPool.untagged_store_count || 0)
  // Untagged stores are dropped by autoRdcs' .filter(Boolean), so an Own run
  // silently excludes them today. Surfacing the count is defect D-2's
  // front-end half — a warning only, it never blocks or alters a run.
  const untaggedSelected = (selectedStores || []).filter(x => !storeRdcMap[x]).length

  // Store search metadata: per-store "RDC HUB" tokens (searchable + shown as
  // row suffix) and RDC/HUB groups for one-click bulk selection.
  const storeSearchExtra = useMemo(() => {
    const hubMap = config?.store_hub_map || {}
    const rdcMap = config?.store_rdc_map || {}
    const out = {}
    ;(config?.stores || []).forEach(s => {
      const parts = [rdcMap[s], hubMap[s]].filter(Boolean)
      if (parts.length) out[s] = parts.join(' ')
    })
    return out
  }, [config])
  const storeGroups = useMemo(() => {
    const hubMap = config?.store_hub_map || {}
    const rdcMap = config?.store_rdc_map || {}
    const byKey = {}
    ;(config?.stores || []).forEach(s => {
      [['RDC', rdcMap[s]], ['HUB', hubMap[s]]].forEach(([kind, code]) => {
        if (!code) return
        const key = `${kind}:${code}`
        if (!byKey[key]) byKey[key] = { kind, code, stores: [] }
        byKey[key].stores.push(s)
      })
    })
    return Object.values(byKey)
  }, [config])

  // MAJ_CAT search metadata: per-MAJ_CAT "SEG DIV SUB_DIV SSN" tokens and
  // hierarchy groups for one-click bulk selection (mirrors the store filter).
  const majCatSearchExtra = useMemo(() => {
    const attr = config?.maj_cat_attr_map || {}
    const out = {}
    ;(config?.maj_cats || []).forEach(mc => {
      const a = attr[mc]
      if (!a) return
      const parts = [a.seg, a.div, a.sub_div, a.ssn].filter(Boolean)
      if (parts.length) out[mc] = parts.join(' ')
    })
    return out
  }, [config])
  const majCatGroups = useMemo(() => {
    const attr = config?.maj_cat_attr_map || {}
    const byKey = {}
    ;(config?.maj_cats || []).forEach(mc => {
      const a = attr[mc]
      if (!a) return
      ;[['SEG', a.seg], ['DIV', a.div], ['SUB_DIV', a.sub_div], ['SSN', a.ssn]].forEach(([kind, code]) => {
        if (!code) return
        const key = `${kind}:${code}`
        if (!byKey[key]) byKey[key] = { kind, code, stores: [] }
        byKey[key].stores.push(mc)
      })
    })
    return Object.values(byKey)
  }, [config])

  const handlePause = () => {
    setPaused(p => !p)
    toast(paused ? 'Resumed' : 'Paused — click Resume to continue', { icon: paused ? '\u25b6' : '\u23f8' })
  }

  const handleForceStop = async () => {
    // 1. Abort the local in-flight HTTP request to /listing/generate.
    //    Important: this only stops the browser\u2192server connection \u2014 the
    //    backend already spawned a worker thread which keeps running
    //    until we explicitly tell it to die.
    if (abortRef.current) {
      abortRef.current.abort()
      abortRef.current = null
    }

    // 2. Tell the backend to actually kill the running job.
    //    - cancelBatch: hard-cancel \u2014 sets the in-process cancel event so
    //      worker threads exit, KILLs each worker's SQL Server SPID, marks
    //      PENDING/IN_PROGRESS queue rows FAILED. (Only useful once Stage
    //      C has started; before that no alloc batch exists.)
    //    - killSession: marks the session row FAILED. Works in any stage,
    //      including Stage A/B "preparing..." where no batch exists yet.
    const stops = []
    if (allocBatchId)    stops.push(['batch',   listingAPI.cancelBatch(allocBatchId)])
    if (activeSessionId) stops.push(['session', listingAPI.killSession(activeSessionId)])

    // Fallback: if neither id is set locally (e.g. user reloaded the page
    // mid-run), discover the active session via /active-job and kill that.
    if (stops.length === 0) {
      try {
        const { data } = await listingAPI.activeJob()
        const sid = data?.session_id || data?.data?.session_id
        if (sid) stops.push(['session', listingAPI.killSession(sid)])
      } catch { /* no active job \u2014 local-only stop */ }
    }

    if (stops.length > 0) {
      const results = await Promise.allSettled(stops.map(([, p]) => p))
      const failed  = results.filter(r => r.status === 'rejected')
      if (failed.length === stops.length) {
        toast.error(failed[0].reason?.response?.data?.detail || 'Stop failed')
      } else if (failed.length) {
        toast(`Stopped \u2014 ${stops.length - failed.length}/${stops.length} kill calls succeeded`, { icon: '\u26a0' })
      } else {
        toast.success('Stopped \u2014 backend job killed', { icon: '\u23f9' })
      }
    } else {
      toast('Stopped (local only \u2014 no active backend job)', { icon: '\u23f9' })
    }

    setGenerating(false)
    setPaused(false)
    setActiveJob(null)
    // Clear stale local refs so the activeJob 5s poll's `!allocBatchId`
    // guard correctly admits a fresh run later (and doesn't re-display
    // the just-cancelled batch as RUNNING). The session-status poll's
    // useEffect will tear itself down when activeSessionId becomes null.
    setAllocBatchId(null)
    setActiveSessionId(null)
    setActiveSession(null)
    setAllocProgress(null)
    setAllocFailed([])
    // Refresh active-job poll so the banner clears immediately
    try {
      const { data } = await listingAPI.activeJob()
      setActiveJob(data?.data || data)
    } catch { /* ignore */ }
  }

  const handleGenerate = async () => {
    if (!allocType) {
      toast.error('Select allocation type (Fresh or GRT) before generating.')
      return
    }
    if (!stockConsiderDt) {
      toast.error('Enter the Stock Consider Date before generating (it is mandatory).')
      return
    }
    if (!pickingDt) {
      toast.error('Enter the Picking Date before generating (it is mandatory).')
      return
    }
    if (parkedRuns.length > 0 && !allowMultiParked) {
      toast.error('A parked session is awaiting review — approve or reject it from the Parked Runs section, or enable "Allow multiple parked" to stack snapshots.')
      return
    }
    const missingCount = hierGaps?.missing?.length || 0
    if (missingCount > 0 && !hierGapsDismissed) {
      toast.error(`${missingCount} MAJ_CATs are missing from ARS_GRID_HIERARCHY and will be skipped. Review the banner above and click "Generate Anyway" to proceed.`)
      setHierGapsExpanded(true)
      return
    }
    const controller = new AbortController()
    abortRef.current = controller
    setGenerating(true)
    try {
      const payload = {
        rdc_mode: rdcMode,
        store_codes: selectedStores,
        maj_cat_values: selectedMajCats,
        run_mode: runMode,
        mix_mode: mixMode,
        mix_factor: Math.min(5, Math.max(0.5, parseFloat(mixFactor) || 1.2)),
        slot_counter: !!slotCounter,
        slot_plan_basis: slotBasis,
        slot_half_from: Math.min(0.95, Math.max(0, parseFloat(slotHalfFrom) || 0)),
        slot_live_rule: slotLiveRule,
        slot_plan_zero: slotPlanZero,
        slot_option_growth: !!slotOptionGrowth,
        stock_threshold_pct: parseFloat(stockThresholdPct) || 0.6,
        excess_multiplier: parseFloat(excessMultiplier) || 2.0,
        hold_days: parseInt(holdDays, 10) || 0,
        age_threshold: parseInt(ageThreshold, 10) || 15,
        req_weight: parseFloat(reqWeight) || 0.4,
        fill_weight: parseFloat(fillWeight) || 0.6,
        apply_sec_cap_in_normal: !!applySecCapInNormal,
        default_acs_d: parseFloat(defaultAcsD) || 18,
        min_size_count: enableMinSize ? (parseInt(minSizeCount, 10) || 3) : 0,
        size_threshold: parseFloat(sizeThreshold) || 0.6,
        size_cont_threshold: Math.min(Math.max(parseFloat(sizeContThreshold) || 0, 0), 1),
        tbl_size_check: tblSizeCheck,
        pri_ct_check_rl: !!priCheckRL,
        pri_ct_check_tbc: !!priCheckTBC,
        // Checkbox forces strict 100%; otherwise the slider value applies.
        mj_req_growth_pct: mbqGrowthUseDefault ? 100 : (parseFloat(mjReqGrowthPct) || 100),
        // Per-OPT_TYPE dispatch caps.  PRI ≥ 100% toggle action:
        //   • PRI ≥ 100% (RL) ON  → RL cap = Grid MBQ Growth % (default)
        //   • PRI ≥ 100% (RL) OFF → RL cap = user-set "RL Dispatch Cap %" slider
        //   • Same for TBC
        //   • TBL has no PRI toggle and ALWAYS tracks growth (default)
        // The Dispatch Cap slider is rendered only when the PRI toggle is
        // OFF — that's the path that actually consumes its value.
        rl_mbq_cap_pct:  priCheckRL
          ? (mbqGrowthUseDefault ? 100 : (parseFloat(mjReqGrowthPct) || 100))
          : (parseFloat(rlMbqCapPct)  || 100),
        tbc_mbq_cap_pct: priCheckTBC
          ? (mbqGrowthUseDefault ? 100 : (parseFloat(mjReqGrowthPct) || 100))
          : (parseFloat(tbcMbqCapPct) || 100),
        tbl_mbq_cap_pct: mbqGrowthUseDefault ? 100 : (parseFloat(mjReqGrowthPct) || 100),
        // Dispatch mode: SCALED = round-then-shave partial OPT;
        // COMPLETE = all-or-skip, leave werks_cap for next OPT. UI uses a
        // single control for both RL and TBC; engine keeps them as separate
        // params so direct-API callers can still split them if they want.
        rl_dispatch_mode:  dispatchMode,
        tbc_dispatch_mode: dispatchMode,
        mj_need_basis: mjNeedBasis,
        size_uplift: !!sizeUplift,
        size_uplift_types: (sizeUpliftTypes.length ? sizeUpliftTypes : ['TBL']).join(','),
        size_uplift_bands: String(sizeUpliftBands || '0.4-0.6,0.6-0.8,0.8-1'),
        size_uplift_max_factor: Math.min(3, Math.max(1, parseFloat(sizeUpliftMax) || 1.5)),
        slot_fill: !!slotFill,
        slot_fill_max_x: (() => {
          const v = parseFloat(slotFillMaxX)
          return !Number.isFinite(v) || v <= 0 ? 0 : Math.min(5, Math.max(1, v))
        })(),
        slot_fill_grid_checks: !!slotFillGridChecks,
        // per_opt is the only engine — sent explicitly for clarity; the
        // backend 400s on any other value (removal 2026-07-10).
        allocation_mode: 'per_opt',
        parallel_workers: parseInt(parallelWorkers, 10) || 8,
        use_writer_queue: useWriterQueue,
        ssn_values: selectedSsn,
        opt_types: ({ all: ['RL','TBC','TBL'], rl: ['RL'], rl_tbc: ['RL','TBC'] })[allocOtFilter] || ['RL','TBC','TBL'],
        allow_multi_parked: !!allowMultiParked,
        cont_fallback_mode: contFallbackMode,
        // Run dates (information-only) — stamped onto allocation output rows.
        stock_consider_dt: stockConsiderDt,
        picking_dt: pickingDt || null,
        // Fresh/GRT pool + hold suppression (FSD FS-03) — snake_case, no bridge.
        alloc_type: allocType,
        skip_hold_upc: !!skipHoldUPC,
        // UI toggles are "skip hold"; backend expects "apply hold" — invert.
        apply_hold_seg_app: !skipHoldSegApp,
        apply_hold_seg_gm: !skipHoldSegGm,
      }
      if (rdcMode === 'own') {
        payload.rdc_values = autoRdcs
      } else if (rdcMode === 'cross') {
        payload.cross_from = crossFrom
        payload.cross_to = autoRdcs
      } else if (rdcMode === 'all') {
        // Ignored by the backend unless ALC_RDC_CENTRAL_POOL is active.
        payload.rdc_split_policy = rdcSplitPolicy
        payload.rdc_max_split = rdcMaxSplit
      }
      // Reset previous batch state so the progress panel doesn't show stale data.
      setAllocBatchId(null); setAllocProgress(null); setAllocFailed([])
      // Async: backend returns {session_id, alloc_batch_id, status:'RUNNING'}
      // within milliseconds and runs the actual work in a thread. We then
      // poll /listing/sessions/{id} for overall status and (for parallel
      // modes) /listing/alloc-progress for per-MAJ_CAT progress.
      const { data } = await listingAPI.generate(payload, { signal: controller.signal })
      const newSessionId = data?.data?.session_id || null
      const newBatchId   = data?.data?.alloc_batch_id || null
      toast.success(data.message || 'Generation started in background')
      if (newSessionId) setActiveSessionId(newSessionId)
      if (newBatchId)   setAllocBatchId(newBatchId)
      // Immediate first fetches so panels populate without waiting 3s.
      if (newBatchId) {
        try {
          const { data: pd } = await listingAPI.allocProgress(newBatchId)
          setAllocProgress(pd?.progress || null)
          setAllocFailed(pd?.failed || [])
        } catch { /* ignore */ }
      }
    } catch (e) {
      if (e.name === 'CanceledError' || e.code === 'ERR_CANCELED') {
        // Force stop — already handled in handleForceStop
      } else {
        toast.error(e.response?.data?.detail || 'Generate failed')
      }
      setGenerating(false)
    }
    // Note: we do NOT setGenerating(false) on success — the background
    // job is still running. The session-status poll below clears it
    // when the row flips from RUNNING to SUCCESS/FAILED.
  }

  // ── Live progress polling for the current allocation batch ──────────
  // Polls /listing/alloc-progress every 5s while a parallel run is in
  // flight (skipped while the tab is hidden). Stops automatically once nothing is PENDING / IN_PROGRESS.
  useEffect(() => {
    if (!allocBatchId) return
    if (!generating && allocProgress &&
        allocProgress.pending === 0 && allocProgress.in_progress === 0) {
      return  // already complete — no need to poll
    }
    const tick = async () => {
      if (document.hidden) return
      try {
        const { data } = await listingAPI.allocProgress(allocBatchId)
        setAllocProgress(data?.progress || null)
        setAllocFailed(data?.failed || [])
        setLastUpdate(Date.now())
        if (data?.progress &&
            data.progress.pending === 0 && data.progress.in_progress === 0) {
          if (allocPollRef.current) {
            clearInterval(allocPollRef.current)
            allocPollRef.current = null
          }
        }
      } catch { /* swallow — keep polling */ }
    }
    tick()
    allocPollRef.current = setInterval(tick, 5000)
    return () => {
      if (allocPollRef.current) {
        clearInterval(allocPollRef.current)
        allocPollRef.current = null
      }
    }
  }, [allocBatchId, generating])

  // ── Session-status polling (async generate flow) ─────────────────────
  // /listing/generate now returns immediately and the real work runs in a
  // background thread. Poll the session row every 5s (skipped while the
  // tab is hidden). When STATUS flips
  // out of RUNNING (SUCCESS or FAILED), clear the in-flight UI state and
  // refresh the page-level data.
  useEffect(() => {
    if (!activeSessionId) return
    const tick = async () => {
      if (document.hidden) return
      try {
        const { data } = await listingAPI.session(activeSessionId)
        const sess = data?.session || null
        setActiveSession(sess)
        if (sess && sess.status && sess.status !== 'RUNNING') {
          if (sessionPollRef.current) {
            clearInterval(sessionPollRef.current)
            sessionPollRef.current = null
          }
          setGenerating(false)
          setPaused(false)
          if (sess.status === 'SUCCESS') {
            const parkedSuffix = sess.parked_status === 'PARKED'
              ? ' — parked for review'
              : sess.parked_status === 'SKIPPED_ERROR'
                ? ' (parking skipped — see logs)'
                : ''
            const msg = `Listing complete: ${
              (sess.alloc_rows || 0).toLocaleString()} rows in ${
              sess.duration_sec != null ? sess.duration_sec.toFixed(1) + 's' : '—'
            }${parkedSuffix}`
            if (sess.parked_status === 'SKIPPED_ERROR') {
              toast(msg, { icon: '⚠️' })
            } else {
              toast.success(msg)
            }
            // Refresh page data now that work is done.
            loadConfig(); loadSummary(); setColFilters({}); loadPreview(1, {})
            loadParkedRuns()
          } else if (sess.status === 'CANCELLED') {
            // User explicitly cancelled — show a neutral toast (not an
            // error). The cancel is permanent: queue rows are CANCELLED
            // (not FAILED), so retry-failed cannot resurrect them.
            toast(`Listing cancelled: ${sess.error_msg || 'stopped by user'}`,
                  { icon: '⏹' })
          } else {
            toast.error(`Listing FAILED: ${sess.error_msg || 'unknown error'}`)
          }
        }
      } catch { /* keep polling */ }
    }
    tick()
    sessionPollRef.current = setInterval(tick, 5000)
    return () => {
      if (sessionPollRef.current) {
        clearInterval(sessionPollRef.current)
        sessionPollRef.current = null
      }
    }
  }, [activeSessionId])

  // ── Detect any Python job already running on the server ────────────
  // Calls /listing/active-job on mount, then every 5s while a job runs and
  // every 20s while nothing does. If the server reports an in-flight batch
  // and we don't already have one locally, adopt it so the Live Run
  // dashboard updates without the user having to refresh.
  // Self-scheduling (not setInterval) and paused while the tab is hidden: a
  // throttled/sleeping tab used to queue hundreds of ticks and flush them on
  // wake, exhausting the backend's DB pool (QueuePool limit … reached).
  useEffect(() => {
    let cancelled = false
    let inFlight = false
    let jobLive = false
    const schedule = () => {
      if (cancelled) return
      activeJobPollRef.current = setTimeout(run, jobLive ? 5000 : 20000)
    }
    const run = async () => {
      if (cancelled || inFlight) return
      if (document.hidden) { schedule(); return }
      inFlight = true
      try { await tick() } finally { inFlight = false; schedule() }
    }
    const onVisible = () => {
      if (document.hidden || cancelled) return
      if (activeJobPollRef.current) clearTimeout(activeJobPollRef.current)
      run()
    }
    const tick = async () => {
      try {
        const { data } = await listingAPI.activeJob()
        if (cancelled) return
        let job = data?.active || null
        // Defensive: if the backend reports a job whose linked session has
        // been CANCELLED, treat it as inactive. Belt-and-braces against any
        // future regression where queue rows are wrongly left in PENDING/
        // IN_PROGRESS for a cancelled session.
        if (job?.batch_id) {
          try {
            const { data: sd } = await listingAPI.session(job.batch_id)
            const status = sd?.session?.status
            if (status === 'CANCELLED' || status === 'FAILED') job = null
          } catch { /* keep job — best-effort guard */ }
        }
        jobLive = !!job
        setActiveJob(job)
        setLastUpdate(Date.now())
        if (job && !allocBatchId) {
          setAllocBatchId(job.batch_id)
          setAllocProgress(job.progress || null)
          setAllocFailed(job.failed || [])
          // job.mode no longer adopted — per_opt is the only engine.
        }
      } catch { /* ignore — keep polling */ }
    }
    run()
    document.addEventListener('visibilitychange', onVisible)
    return () => {
      cancelled = true
      document.removeEventListener('visibilitychange', onVisible)
      if (activeJobPollRef.current) {
        clearTimeout(activeJobPollRef.current)
        activeJobPollRef.current = null
      }
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  // ── 1s ticker so "updated Xs ago" stays live without extra fetches ─
  useEffect(() => {
    const id = setInterval(() => setNow(Date.now()), 1000)
    return () => clearInterval(id)
  }, [])

  // ── RDC stock vs alloc contribution — refetch when MAJ_CAT selection
  //    changes or alloc completion ticks. Uses the live summary as a
  //    revision marker so the chart updates as new MAJ_CATs DONE.
  useEffect(() => {
    let cancelled = false
    const fetchContrib = async () => {
      if (!config?.listing_exists) { setContribData([]); return }
      try {
        const { data } = await listingAPI.contribution(selectedMajCats || [])
        if (!cancelled) setContribData(data?.data || [])
      } catch { /* quiet — error toast already suppressed */ }
    }
    fetchContrib()
    return () => { cancelled = true }
  }, [
    config?.listing_exists,
    selectedMajCats.join('|'),
    summary?.alloc_rows,        // refetch as more rows allocate
    allocProgress?.done,        // refetch as MAJ_CATs complete
  ])

  const handleCancelBatch = async () => {
    if (!allocBatchId) return
    if (!await confirmDialog({
      tone: 'danger', title: 'Force-cancel this batch?', subtitle: allocBatchId, mono: true,
      body: 'MAJ_CATs that wait or are running are marked FAILED.', confirmLabel: 'Force cancel', cancelLabel: 'Keep it running',
    })) return
    setCancellingBatch(true)
    try {
      const { data } = await listingAPI.cancelBatch(allocBatchId)
      toast.success(`Cancelled ${data.cancelled} row(s)`)
      try {
        const { data: pd } = await listingAPI.allocProgress(allocBatchId)
        setAllocProgress(pd?.progress || null)
        setAllocFailed(pd?.failed || [])
      } catch { /* ignore */ }
      setActiveJob(null)
    } catch (e) {
      toast.error(e.response?.data?.detail || 'Cancel failed')
    } finally {
      setCancellingBatch(false)
    }
  }

  const handleRetryFailed = async () => {
    if (!allocBatchId) return
    setRetryingFailed(true)
    try {
      const { data } = await listingAPI.retryFailed({
        batch_id: allocBatchId,
        parallel_workers: parseInt(parallelWorkers, 10) || 8,
      })
      // The backend now returns one of:
      //   { retried > 0,  still_failed, progress, failed }  → real retry happened
      //   { retried = 0,  message }                          → nothing was failed (in-flight)
      const retried = data.retried || 0
      const stillFailed = data.still_failed
      if (retried === 0 && data.message) {
        // Already-running case — show backend's explanation, don't claim success.
        toast(data.message, { icon: 'i', duration: 6000 })
      } else if (stillFailed != null && stillFailed > 0) {
        toast.error(
          `Retried ${retried} MAJ_CAT(s); ${stillFailed} still failed. Check logs.`,
          { duration: 8000 },
        )
      } else {
        toast.success(`Retried ${retried} failed MAJ_CAT(s) — all succeeded.`)
      }
      // Push the post-retry progress/failed straight from the response so
      // the UI updates immediately, even if the next poll is a few seconds
      // away. Fall back to a fresh poll if the backend didn't include them.
      if (data.progress) {
        setAllocProgress(data.progress)
        setAllocFailed(data.failed || [])
      } else {
        try {
          const { data: pd } = await listingAPI.allocProgress(allocBatchId)
          setAllocProgress(pd?.progress || null)
          setAllocFailed(pd?.failed || [])
        } catch { /* ignore */ }
      }
      loadSummary()
    } catch (e) {
      toast.error(e.response?.data?.detail || 'Retry failed')
    } finally {
      setRetryingFailed(false)
    }
  }

  const getActiveFilters = (overrideFilters) => {
    const f = overrideFilters !== undefined ? overrideFilters : colFilters
    const active = {}
    for (const [k, v] of Object.entries(f)) {
      if (v && v.trim()) active[k] = v.trim()
    }
    return active
  }

  const loadPreview = async (page = 1, overrideFilters, overrideSearch, overrideTable) => {
    setLoading(true)
    try {
      const tbl = overrideTable || previewTable
      const params = { page, page_size: previewPageSize, table: tbl }
      const active = getActiveFilters(overrideFilters)
      if (Object.keys(active).length > 0) params.filters = JSON.stringify(active)
      const srch = overrideSearch !== undefined ? overrideSearch : globalSearch
      if (srch && srch.trim()) params.search = srch.trim()
      const { data } = await listingAPI.preview(params)
      setPreview(data.data)
      setPreviewPage(page)
    } catch (e) {
      if (e.response?.status === 404) setPreview(null)
      else toast.error('Failed to load preview')
    } finally { setLoading(false) }
  }

  const handleFilterKeyDown = (e) => {
    if (e.key === 'Enter') loadPreview(1)
  }

  const clearAllFilters = () => {
    setColFilters({})
    loadPreview(1, {})
  }

  const handleExport = async () => {
    try {
      toast.loading('Exporting...', { id: 'export' })
      const params = { table: previewTable }
      const active = getActiveFilters()
      if (Object.keys(active).length > 0) params.filters = JSON.stringify(active)
      const { data } = await listingAPI.export(params)
      const url = URL.createObjectURL(data)
      const a = document.createElement('a')
      a.href = url
      a.download = previewTable === 'working' ? 'ARS_LISTING_WORKING.xlsx'
                 : previewTable === 'alloc'   ? 'ARS_ALLOC_WORKING.xlsx'
                 : 'ARS_LISTING.xlsx'
      a.click()
      URL.revokeObjectURL(url)
      toast.success('Export complete', { id: 'export' })
    } catch (e) {
      toast.error('Export failed', { id: 'export' })
    }
  }

  // no manual RDC toggle needed — auto-detected from stores

  const totalPages = preview ? Math.ceil(preview.total / preview.page_size) : 0
  const hasColFilters = Object.values(colFilters).some(v => v && v.trim())

  const _btn = (active, color = C.primary) => ({
    height: 24, fontSize: 9, fontWeight: 700, borderRadius: 4, cursor: 'pointer', padding: '0 10px',
    background: active ? color : '#fff', color: active ? '#fff' : C.textSub,
    border: `1px solid ${active ? color : '#e2e8f0'}`,
  })
  const _lbl = { fontSize: 8, fontWeight: 600, color: C.textSub, marginBottom: 2, letterSpacing: '.03em' }
  const _inp = { height: 22, fontSize: 11, fontWeight: 700, textAlign: 'center', borderRadius: 4,
    border: `1px solid ${C.inputBd}`, background: C.inputBg, padding: '0 4px', width: '100%' }
  const _card = { background: C.card, border: `1px solid ${C.cardBorder}`, borderRadius: 6, padding: '8px 10px' }

  // Chart data derivation
  // OPT_TYPE color map: RL=green, NL=purple, TBL=blue, TBC=amber, MIX=red, UNTAGGED=grey
  const OPT_COLOR = { RL: '#059669', NL: '#7c3aed', TBL: '#2563eb', TBC: '#d97706', MIX: '#dc2626', UNTAGGED: '#9ca3af' }
  const PIE_COLORS_FALLBACK = ['#059669', '#2563eb', '#d97706', '#dc2626', '#7c3aed', '#06b6d4']
  const optTypeChartData = summary?.by_opt_type
    ? Object.entries(summary.by_opt_type).map(([k, v]) => ({ name: k, value: v, color: OPT_COLOR[k] || '#9ca3af' }))
    : []
  const allocChartData = summary?.alloc_by_opt_type
    ? Object.entries(summary.alloc_by_opt_type).filter(([, v]) => v > 0).map(([k, v]) => ({ name: k, qty: v, color: OPT_COLOR[k] || '#4f46e5' }))
    : []

  // Derived metrics for the new layout — REQ/MBQ/ALLOC_QTY/HOLD_QTY are
  // backed by FLOAT in SQL but represent unit counts, so round to int
  // before display.
  const totalAllocQty = Math.round(summary?.by_rdc ? summary.by_rdc.reduce((s,r) => s + (r.alloc_qty || 0), 0) : 0)
  const totalHoldQty  = Math.round(summary?.totals?.hold_qty ?? (summary?.by_rdc ? summary.by_rdc.reduce((s,r) => s + (r.hold_qty || 0), 0) : 0))
  const holdByRdc     = (summary?.by_rdc || []).map(r => ({ rdc: String(r.rdc ?? ''), hold_qty: r.hold_qty || 0 }))
  const newPct = summary?.totals?.total ? Math.round((summary.totals.new / summary.totals.total) * 100) : 0
  const allocPct = summary?.totals?.total && summary?.alloc_rows ? Math.round((summary.alloc_rows / summary.totals.total) * 100) : 0
  const avgPerStore = summary?.totals?.stores ? Math.round(summary.totals.total / summary.totals.stores) : 0

  // Top/Bottom MAJ_CAT chart — sorted on the fly per current selectors
  const sortedMajCats = [...(summary?.by_maj_cat || [])]
    .sort((a, b) => (b.alloc_qty || 0) - (a.alloc_qty || 0))
  const rankedMajCats = (majcatRankDir === 'top'
    ? sortedMajCats.slice(0, majcatRankN)
    : sortedMajCats.slice(-majcatRankN)
  ).reverse() // largest at top in horizontal bar

  // Top/Bottom store chart — same shape, derived from summary.by_store
  const sortedStores = [...(summary?.by_store || [])]
    .sort((a, b) => (b.alloc_qty || 0) - (a.alloc_qty || 0))
  const rankedStores = (storeRankDir === 'top'
    ? sortedStores.slice(0, storeRankN)
    : sortedStores.filter(s => (s.alloc_qty || 0) > 0).slice(-storeRankN)
  ).reverse()

  // Store-status chart (STSTATUS from Master_ALC_INPUT_ST_MASTER)
  const STSTATUS_COLORS = ['#059669', '#2563eb', '#d97706', '#7c3aed', '#dc2626', '#06b6d4', '#9ca3af']
  const storeStatusChartData = (summary?.by_store_status || [])
    .map((r, i) => ({ name: r.status, value: r.count, color: STSTATUS_COLORS[i % STSTATUS_COLORS.length] }))

  // Hub-wise allocation chart (joined via store master HUB column)
  const hubChartData = (summary?.by_hub || [])
    .filter(r => (r.alloc_qty || 0) > 0 || (r.hold_qty || 0) > 0)
    .map(r => ({ hub: r.hub, alloc_qty: r.alloc_qty || 0, hold_qty: r.hold_qty || 0 }))

  const hierMissing = hierGaps?.missing || []
  const hierPartial = hierGaps?.partial || []
  const hierHasGaps = hierMissing.length > 0 || hierPartial.length > 0

  return (
    <div style={{ color: C.text, fontFamily: 'inherit', display: 'flex', flexDirection: 'column', gap: 10, padding: '4px 2px' }}>

      {/* MIX factor per category — full-screen window; at the page root so a page refresh keeps its state */}
      {mixFactorOpen && (
        <MixFactorWindow onClose={() => setMixFactorOpen(false)} pageDefault={parseFloat(mixFactor) || 1.2}
          canEdit={canEditSettings} />
      )}
      {sizeUpliftOpen && (
        <SizeUpliftWindow onClose={() => setSizeUpliftOpen(false)} pageBands={sizeUpliftBands}
          canEdit={canEditSettings} />
      )}

      {/* ═══════════ ARS_GRID_HIERARCHY Pre-Flight Banner ═══════════ */}
      {hierHasGaps && (
        <div style={{
          background: hierGapsDismissed ? '#fffbeb' : '#fef3c7',
          borderTop: `1px solid ${hierGapsDismissed ? '#fcd34d' : '#f59e0b'}`,
          borderRight: `1px solid ${hierGapsDismissed ? '#fcd34d' : '#f59e0b'}`,
          borderBottom: `1px solid ${hierGapsDismissed ? '#fcd34d' : '#f59e0b'}`,
          borderLeft: `4px solid #d97706`,
          borderRadius: 8, padding: '10px 14px',
          boxShadow: '0 1px 3px rgba(0,0,0,0.05)',
        }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
            <AlertTriangle size={18} color="#b45309" style={{ flexShrink: 0 }}/>
            <div style={{ flex: 1, fontSize: 12, color: '#78350f' }}>
              <span style={{ fontWeight: 700, color: '#92400e' }}>
                {hierMissing.length > 0 && `${hierMissing.length} MAJ_CAT${hierMissing.length === 1 ? '' : 's'} missing`}
                {hierMissing.length > 0 && hierPartial.length > 0 && ' · '}
                {hierPartial.length > 0 && `${hierPartial.length} partial`}
                {' '}from ARS_GRID_HIERARCHY
              </span>
              <span style={{ marginLeft: 6, color: '#78350f' }}>
                — these will be skipped during listing. Run the relevant grids in Grid Builder to populate them.
              </span>
              {hierGaps?.expected != null && (
                <span style={{ marginLeft: 6, color: '#a16207', fontWeight: 600 }}>
                  ({hierGaps.covered}/{hierGaps.expected} covered)
                </span>
              )}
            </div>
            <button onClick={() => setHierGapsExpanded(v => !v)}
              style={{ height: 26, padding: '0 10px', fontSize: 11, fontWeight: 700,
                background: '#fff', color: '#92400e', border: '1px solid #fcd34d',
                borderRadius: 5, cursor: 'pointer', display: 'flex', alignItems: 'center', gap: 4 }}>
              {hierGapsExpanded ? <ChevronUp size={12}/> : <ChevronDown size={12}/>}
              {hierGapsExpanded ? 'Hide' : 'Details'}
            </button>
            <button onClick={() => navigate('/data-prep/store-stock')}
              style={{ height: 26, padding: '0 10px', fontSize: 11, fontWeight: 700,
                background: '#d97706', color: '#fff', border: 'none',
                borderRadius: 5, cursor: 'pointer' }}>
              Grid Builder →
            </button>
            <button onClick={loadHierGaps}
              title="Re-check after running grids"
              style={{ height: 26, width: 26, background: '#fff', color: '#92400e',
                border: '1px solid #fcd34d', borderRadius: 5, cursor: 'pointer',
                display: 'flex', alignItems: 'center', justifyContent: 'center' }}>
              <RefreshCw size={12}/>
            </button>
            <button onClick={() => setHierGapsDismissed(true)}
              title="Acknowledge and allow Generate anyway"
              style={{ height: 26, padding: '0 10px', fontSize: 10, fontWeight: 700,
                background: hierGapsDismissed ? '#fbbf24' : '#fff',
                color: hierGapsDismissed ? '#fff' : '#92400e',
                border: '1px solid #fcd34d', borderRadius: 5,
                cursor: hierGapsDismissed ? 'default' : 'pointer' }}
              disabled={hierGapsDismissed}>
              {hierGapsDismissed ? '✓ Acknowledged' : 'Generate Anyway'}
            </button>
          </div>

          {hierGapsExpanded && (
            <div style={{ marginTop: 10, paddingTop: 10, borderTop: '1px dashed #fcd34d',
              display: 'grid', gridTemplateColumns: hierPartial.length > 0 ? '1fr 1fr' : '1fr', gap: 12 }}>
              {hierMissing.length > 0 && (
                <div>
                  <div style={{ fontSize: 10, fontWeight: 700, color: '#92400e',
                    textTransform: 'uppercase', letterSpacing: 0.4, marginBottom: 4 }}>
                    Missing ({hierMissing.length})
                  </div>
                  <div style={{ maxHeight: 120, overflowY: 'auto', display: 'flex',
                    flexWrap: 'wrap', gap: 4, padding: 4, background: '#fff',
                    border: '1px solid #fde68a', borderRadius: 4 }}>
                    {hierMissing.map(mc => (
                      <span key={mc} style={{
                        fontSize: 10, fontWeight: 700, padding: '2px 6px',
                        background: '#fef3c7', color: '#92400e',
                        borderRadius: 3, fontFamily: 'ui-monospace, Menlo, Consolas, monospace',
                      }}>{mc}</span>
                    ))}
                  </div>
                </div>
              )}
              {hierPartial.length > 0 && (
                <div>
                  <div style={{ fontSize: 10, fontWeight: 700, color: '#92400e',
                    textTransform: 'uppercase', letterSpacing: 0.4, marginBottom: 4 }}>
                    Partial — NULL grid columns ({hierPartial.length})
                  </div>
                  <div style={{ maxHeight: 120, overflowY: 'auto',
                    background: '#fff', border: '1px solid #fde68a', borderRadius: 4 }}>
                    {hierPartial.map(p => (
                      <div key={p.maj_cat} style={{
                        display: 'flex', gap: 6, padding: '3px 6px', fontSize: 10,
                        borderBottom: '1px solid #fef3c7' }}>
                        <span style={{ fontWeight: 700, color: '#92400e',
                          fontFamily: 'ui-monospace, Menlo, Consolas, monospace',
                          minWidth: 80 }}>{p.maj_cat}</span>
                        <span style={{ color: '#a16207' }}>
                          {(p.null_cols || []).join(', ')}
                        </span>
                      </div>
                    ))}
                  </div>
                </div>
              )}
            </div>
          )}
        </div>
      )}

      {/* ═══════════ Page Header + Primary Actions ═══════════ */}
      <div style={{
        display: 'flex', alignItems: 'center', justifyContent: 'space-between',
        flexWrap: 'wrap', gap: 8,
        background: 'linear-gradient(135deg, #fff 0%, #f8fafc 100%)',
        border: `1px solid ${C.cardBorder}`, borderRadius: 10, padding: '10px 14px',
        boxShadow: '0 1px 3px rgba(0,0,0,0.04)',
      }}>
        <div>
          <h1 style={{ fontSize: 15, fontWeight: 700, color: C.text, margin: 0, display: 'flex', alignItems: 'center', gap: 10 }}>
            <div style={{ width: 28, height: 28, borderRadius: 7, background: `linear-gradient(135deg, ${C.primary}, #7c3aed)`,
              display: 'flex', alignItems: 'center', justifyContent: 'center', boxShadow: '0 2px 6px rgba(79,70,229,0.3)' }}>
              <List size={14} color="#fff"/>
            </div>
            Listing Generation &amp; Allocation
            <ScopeNote />
          </h1>
          <div style={{ fontSize: 10, color: C.textMuted, marginTop: 4, paddingLeft: 38 }}>
            Score, rank, list, and allocate options across stores · output → ARS_LISTING / ARS_LISTING_WORKING / ARS_ALLOC_WORKING
          </div>
        </div>
        <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center' }}>
          {generating ? (
            <>
              <button onClick={handlePause} disabled={!canRun}
                title={canRun ? undefined : noPerm('Run')}
                style={{ height: 38, borderRadius: 8, fontSize: 12, fontWeight: 700, color: '#fff', padding: '0 16px',
                  cursor: canRun ? 'pointer' : 'not-allowed', opacity: canRun ? 1 : 0.5,
                  background: paused ? 'linear-gradient(135deg, #059669, #047857)' : 'linear-gradient(135deg, #d97706, #b45309)',
                  border: 'none', display: 'flex', alignItems: 'center', gap: 6,
                  boxShadow: paused ? '0 2px 6px rgba(5,150,105,0.3)' : '0 2px 6px rgba(217,119,6,0.3)' }}>
                {paused ? <><Play size={14}/> Resume</> : <><Pause size={14}/> Pause</>}
              </button>
              <button onClick={handleForceStop} disabled={!canRun}
                title={canRun ? undefined : noPerm('Run')}
                style={{ height: 38, borderRadius: 8, fontSize: 12, fontWeight: 700, color: '#fff', padding: '0 16px',
                  cursor: canRun ? 'pointer' : 'not-allowed', opacity: canRun ? 1 : 0.5,
                  background: 'linear-gradient(135deg, #dc2626, #b91c1c)',
                  border: 'none', display: 'flex', alignItems: 'center', gap: 6,
                  boxShadow: '0 2px 6px rgba(220,38,38,0.3)' }}>
                <Square size={13}/> Stop
              </button>
            </>
          ) : (
            <>
              {/* Allocation-mode selector — only relevant when allocation runs.
                  Compact inline group to the left of Generate. */}
              <div style={{
                display: 'flex', alignItems: 'center', gap: 6, padding: '4px 10px',
                background: '#fff', border: `1px solid ${C.cardBorder}`,
                borderRadius: 8, minHeight: 38, flexWrap: 'wrap',
              }}>
                <span style={{ fontSize: 10, fontWeight: 700, color: C.textMuted,
                  textTransform: 'uppercase', letterSpacing: 0.4 }}>OPT Types</span>
                {[['all','All (RL→TBC→TBL)'],['rl','RL only'],['rl_tbc','RL + TBC']].map(([val, label]) => (
                  <label key={val}
                    style={{ display: 'flex', alignItems: 'center', gap: 4, fontSize: 10,
                      cursor: 'pointer', whiteSpace: 'nowrap',
                      color: allocOtFilter === val ? '#4f46e5' : C.textSub,
                      fontWeight: allocOtFilter === val ? 700 : 500 }}>
                    <input type="radio" name="alloc_ot_filter"
                      checked={allocOtFilter === val}
                      onChange={() => setAllocOtFilter(val)}
                      style={{ margin: 0, cursor: 'pointer', accentColor: '#4f46e5' }}/>
                    {label}
                  </label>
                ))}
                {/* per_opt is the only allocation engine (2026-07-10 removal —
                    see backend/app/docs/REMOVAL_PLAN_PER_OPT_ONLY.md). The
                    Pandas/Sequential radios and the Order A/B selector were
                    removed with it; Workers + Writer-Q still apply. */}
                <span style={{ width: 1, alignSelf: 'stretch', background: '#e2e8f0' }}/>
                <span style={{ fontSize: 10, color: C.textMuted }}
                  title='Number of parallel worker threads. Capped at 8 — more would saturate the Python GIL in this uvicorn process and freeze unrelated requests like /auth/login.'>
                  workers
                </span>
                <input type="number" min={2} max={8}
                  value={parallelWorkers}
                  onChange={(e) => setParallelWorkers(e.target.value)}
                  style={{ width: 48, height: 26, fontSize: 11,
                    border: `1px solid ${C.cardBorder}`, borderRadius: 6,
                    padding: '0 6px', textAlign: 'center' }}/>
                {/* Writer-queue toggle (Pattern A) — routes all DB writes
                    through one thread to eliminate worker-worker deadlocks.
                    Recommended ON for 4+ workers. */}
                <span style={{ fontSize: 10, fontWeight: 700, color: C.textMuted,
                  textTransform: 'uppercase', letterSpacing: 0.4, marginLeft: 4 }}
                  title='Routes all DB writes through a single thread to prevent the "deadlocked on lock | generic waitable object" failures. Recommended ON for 4+ workers. OFF reverts to the legacy direct-write path.'>
                  Writer-Q
                </span>
                <button type="button"
                  onClick={() => setUseWriterQueue(v => !v)}
                  title={useWriterQueue
                    ? 'ON — single-writer mode (no deadlocks). Click to switch off.'
                    : 'OFF — legacy mode (workers write directly, risk of deadlocks). Click to switch on.'}
                  style={{ height: 26, padding: '0 10px', fontSize: 10, fontWeight: 700,
                    borderRadius: 5, cursor: 'pointer',
                    border: `1.5px solid ${useWriterQueue ? '#059669' : C.cardBorder}`,
                    background: useWriterQueue ? '#d1fae5' : '#fff',
                    color: useWriterQueue ? '#065f46' : C.textSub,
                    display: 'flex', alignItems: 'center', gap: 4 }}>
                  <span style={{ width: 6, height: 6, borderRadius: '50%',
                    background: useWriterQueue ? '#059669' : '#cbd5e1' }}/>
                  {useWriterQueue ? 'ON' : 'OFF'}
                </button>
              </div>
              {/* Parking mode moved to Settings → Application (admin-only).
                  `allowMultiParked` is still loaded from /listing/config and
                  read by the run-block logic below. */}
              {(() => {
                const parkedBlocks = (parkedRuns.length > 0 && !allowMultiParked) || !canRun
                return (
                  <button onClick={handleGenerate}
                    disabled={parkedBlocks}
                    title={!canRun ? noPerm('Run') : parkedBlocks ? 'A parked session is awaiting review — approve/reject it, or ask an admin to switch Parking to Multiple in Settings → Application' : undefined}
                    style={{ height: 38, borderRadius: 8, fontSize: 13, fontWeight: 700, color: '#fff', padding: '0 22px',
                      cursor: parkedBlocks ? 'not-allowed' : 'pointer',
                      background: parkedBlocks ? '#94a3b8' : runMode === 'full' ? 'linear-gradient(135deg, #7c3aed, #9333ea)' : 'linear-gradient(135deg, #4f46e5, #7c3aed)',
                      border: 'none', display: 'flex', alignItems: 'center', gap: 6,
                      boxShadow: parkedBlocks ? 'none' : '0 3px 8px rgba(79,70,229,0.3)',
                      opacity: parkedBlocks ? 0.7 : 1 }}>
                    <Play size={15}/> Generate {runMode === 'full' ? 'Full Pipeline' : 'Listing'}
                  </button>
                )
              })()}
              {config?.listing_exists && canExport && (
                <button onClick={handleExport}
                  style={{ height: 38, borderRadius: 8, fontSize: 12, fontWeight: 600, color: C.green, padding: '0 14px',
                    background: '#fff', border: `1px solid ${C.greenBd}`, cursor: 'pointer',
                    display: 'flex', alignItems: 'center', gap: 6 }}>
                  <Download size={13}/> Export
                </button>
              )}
              <button onClick={() => navigate('/data-prep/listing/logs')}
                title="Review past Generate sessions and per-session logs"
                style={{ height: 38, borderRadius: 8, fontSize: 12, fontWeight: 600,
                  color: C.text, padding: '0 14px',
                  background: '#fff', border: `1px solid ${C.cardBorder}`,
                  cursor: 'pointer',
                  display: 'flex', alignItems: 'center', gap: 6 }}>
                <FileText size={13}/> View Logs
              </button>
              <button onClick={() => navigate(`/data-prep/listing/run-params${activeSessionId ? `?session=${activeSessionId}` : ''}`)}
                title="Review every tunable + condition that produced a run (view or compare two runs)"
                style={{ height: 38, borderRadius: 8, fontSize: 12, fontWeight: 600,
                  color: C.text, padding: '0 14px',
                  background: '#fff', border: `1px solid ${C.cardBorder}`,
                  cursor: 'pointer',
                  display: 'flex', alignItems: 'center', gap: 6 }}>
                <Sliders size={13}/> Run Parameters
              </button>
            </>
          )}
        </div>
      </div>

      {/* ═══════════ KPI Tiles — top-line numbers ═══════════ */}
      <Section id="kpi" title="Key Numbers" icon={Database}
        hidden={!!hiddenSections.kpi} onToggle={toggleSection}>
      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(165px, 1fr))', gap: 6 }}>
        <KpiTile icon={Database} label="MSA" value={config?.msa_gen_art_rows} accent="#0891b2"
          sub={(() => {
            const mcCount = (summary?.by_maj_cat || []).length
            const qtyPart = summary?.msa_qty != null
              ? `${(summary.msa_qty || 0).toLocaleString()} qty · gen-art`
              : 'gen-art rows'
            return mcCount > 0 ? `${qtyPart} · ${mcCount} MAJ_CATs` : qtyPart
          })()}
          onClick={(summary?.by_maj_cat || []).length > 0 ? () => setMajCatModalOpen(true) : undefined}/>
        <KpiTile icon={Database} label="Grid" value={config?.grid_gen_art_rows} accent="#0891b2" sub="grid rows"/>
        {/* Stores: show "listed / active" — e.g. 5 / 346 active */}
        <KpiTile icon={List} label="Stores"
          value={summary?.listed_store_count ?? config?.store_count}
          accent={C.blue}
          sub={summary?.listed_store_count != null
            ? `${(summary.listed_store_count || 0).toLocaleString()} of ${(summary?.active_store_count ?? config?.store_count ?? 0).toLocaleString()} active`
            : `${(config?.store_count || 0).toLocaleString()} active`}
          onClick={(summary?.by_store || []).length > 0 ? () => setStoreModalOpen(true) : undefined}/>
        <KpiTile icon={List} label="Listing"
          value={config?.listing_exists ? (config?.listing_rows || 0) : 0}
          accent={config?.listing_exists ? C.green : C.textMuted}
          sub={config?.listing_exists
            ? `${(summary?.totals?.options || 0).toLocaleString()} distinct options`
            : 'not generated yet'}/>
        <KpiTile icon={List} label="NEW Items" value={summary?.totals?.new}
          accent={C.amber}
          sub={summary?.totals?.total ? `${newPct}% of total · ${(summary?.totals?.new_options||0).toLocaleString()} options` : '—'}/>
        <KpiTile icon={BarChart3} label="Total Alloc Qty" value={totalAllocQty}
          accent={C.primary}
          sub={summary?.alloc_rows ? `${(summary?.alloc_rows||0).toLocaleString()} rows · ${allocPct}% of listing` : 'no allocation yet'}/>
        <KpiTile icon={BarChart3} label="Total Hold Qty" value={totalHoldQty}
          accent="#f59e0b"
          sub={totalHoldQty > 0 ? 'reserved for NL/TBL' : 'no hold'}/>
      </div>
      </Section>

      {/* ═══════════ Parked Runs — review queue ═══════════ */}
      {(() => {
        const count = parkedRuns?.length || 0
        if (count === 0 && !parkedExpanded) return null
        return (
          <div style={{ background: C.card, border: `1px solid ${C.cardBorder}`,
            borderRadius: 10, boxShadow: '0 1px 3px rgba(0,0,0,0.04)' }}>
            {/* div with button semantics — a real <button> can't contain the
                nested refresh <button> (invalid DOM nesting) */}
            <div
              role="button" tabIndex={0}
              onClick={() => setParkedExpanded(e => !e)}
              onKeyDown={(e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); setParkedExpanded(x => !x) } }}
              style={{ width: '100%', background: 'transparent', border: 'none',
                padding: '8px 12px', display: 'flex', justifyContent: 'space-between',
                alignItems: 'center', cursor: 'pointer', borderBottom: parkedExpanded
                  ? `1px solid ${C.cardBorder}` : 'none' }}>
              <span style={{ fontSize: 11, fontWeight: 700, color: C.text,
                display: 'flex', alignItems: 'center', gap: 6 }}>
                <Clock size={12} color={C.amber}/>
                Parked Runs <span style={pillStyle(C.amber)}>{count}</span>
                <span style={{ fontWeight: 400, color: C.textMuted, fontSize: 10 }}>
                  awaiting review — Approve to move 5 tables to history, Reject to discard
                </span>
              </span>
              <span style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
                <button
                  onClick={(e) => { e.stopPropagation(); loadParkedRuns() }}
                  title="Refresh parked runs"
                  style={{ height: 22, padding: '0 6px', borderRadius: 4, fontSize: 9,
                    background: '#fff', border: '1px solid #e2e8f0', cursor: 'pointer',
                    display: 'flex', alignItems: 'center', gap: 3, color: C.textSub }}>
                  {parkedLoading ? <Loader2 size={9} className="animate-spin"/> : <RefreshCw size={9}/>}
                </button>
                {parkedExpanded ? <ChevronUp size={14}/> : <ChevronDown size={14}/>}
              </span>
            </div>
            {parkedExpanded && count > 0 && (
              <div style={{ overflowX: 'auto' }}>
                <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 10 }}>
                  <thead>
                    <tr style={{ background: C.headerBg }}>
                      {['Session', 'Started', 'User',
                        'Parked alloc', 'Parked listing',
                        'Ship Qty', 'Hold Qty', 'Run', 'Actions'].map(h => (
                        <th key={h} style={{ padding: '5px 8px', textAlign: 'left',
                          borderBottom: '1px solid #e2e8f0', fontWeight: 700, fontSize: 9,
                          color: C.textSub, whiteSpace: 'nowrap' }}>{h}</th>
                      ))}
                    </tr>
                  </thead>
                  <tbody>
                    {parkedRuns.map(r => (
                      <tr key={r.session_id} style={{ borderBottom: '1px solid #f1f5f9' }}>
                        <td style={{ padding: '5px 8px', fontFamily: 'ui-monospace, Menlo, Consolas, monospace' }}>
                          {r.session_id}
                        </td>
                        <td style={{ padding: '5px 8px', whiteSpace: 'nowrap', color: C.textSub }}>
                          {fmtDateTime(r.started_at)}
                        </td>
                        <td style={{ padding: '5px 8px', color: C.textSub }}>{r.user_name || '—'}</td>
                        <td style={{ padding: '5px 8px', textAlign: 'right', fontWeight: 700 }}>
                          {(r.alloc_parked_rows ?? r.parked_rows ?? 0).toLocaleString()}
                        </td>
                        <td style={{ padding: '5px 8px', textAlign: 'right', fontWeight: 700 }}>
                          {(r.listing_parked_rows ?? 0).toLocaleString()}
                        </td>
                        <td style={{ padding: '5px 8px', textAlign: 'right', color: C.textSub }}>
                          {(r.ship_qty_total || 0).toLocaleString()}
                        </td>
                        <td style={{ padding: '5px 8px', textAlign: 'right', color: C.textSub }}>
                          {(r.hold_qty_total || 0).toLocaleString()}
                        </td>
                        <td style={{ padding: '5px 8px' }}>
                          <span style={statusPillStyle(r.run_status)}>{r.run_status || '—'}</span>
                        </td>
                        <td style={{ padding: '5px 8px', whiteSpace: 'nowrap' }}>
                          <button
                            onClick={() => openParkedDetail(r.session_id)}
                            style={{ height: 22, padding: '0 8px', marginRight: 4,
                              borderRadius: 4, fontSize: 9, fontWeight: 600,
                              background: '#fff', color: C.textSub, border: '1px solid #e2e8f0',
                              cursor: 'pointer' }}>
                            Review
                          </button>
                          {/* R-08: a run that failed or did not park cleanly cannot be
                              approved — button off, reason on hover (server answers 409) */}
                          <ApproveBlockHover run={r}>
                            <button
                              disabled={parkedActionBusy || !canApprove || !!r.approve_block}
                              title={r.approve_block || canApprove ? undefined : noPerm('Approve')}
                              onClick={() => handleApproveParked(r.session_id)}
                              style={{ height: 22, padding: '0 8px', marginRight: 4,
                                borderRadius: 4, fontSize: 9, fontWeight: 700,
                                background: C.green, color: '#fff', border: 'none',
                                cursor: parkedActionBusy || !canApprove || r.approve_block ? 'not-allowed' : 'pointer',
                                opacity: parkedActionBusy || !canApprove || r.approve_block ? 0.5 : 1,
                                ...approveBlockedStyle(r) }}>
                              {parkedActionKind === 'approve' && parkedActionSid === r.session_id
                                ? 'Approving…' : 'Approve'}
                            </button>
                          </ApproveBlockHover>
                          <button
                            disabled={parkedActionBusy || !canApprove}
                            title={canApprove ? undefined : noPerm('Approve')}
                            onClick={() => handleRejectParked(r.session_id)}
                            style={{ height: 22, padding: '0 8px',
                              borderRadius: 4, fontSize: 9, fontWeight: 700,
                              background: '#fef2f2', color: C.red, border: '1px solid #fecaca',
                              cursor: parkedActionBusy || !canApprove ? 'not-allowed' : 'pointer',
                              opacity: parkedActionBusy || !canApprove ? 0.5 : 1 }}>
                            {parkedActionKind === 'reject' && parkedActionSid === r.session_id
                              ? 'Rejecting…' : 'Reject'}
                          </button>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        )
      })()}

      {/* ═══════════ Parked-run detail drawer ═══════════ */}
      {parkedDetailSid && (
        <div style={{ position: 'fixed', inset: 0, background: 'rgba(15,23,42,0.55)',
          zIndex: 50, display: 'flex', alignItems: 'center', justifyContent: 'center',
          padding: 20 }}
          onClick={closeParkedDetail}>
          <div onClick={e => e.stopPropagation()}
            style={{ background: '#fff', borderRadius: 10, width: '95vw', maxWidth: 1400,
              maxHeight: '90vh', display: 'flex', flexDirection: 'column',
              boxShadow: '0 20px 50px rgba(0,0,0,0.25)' }}>
            <div style={{ padding: '10px 14px', borderBottom: `1px solid ${C.cardBorder}`,
              display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
              <div>
                <div style={{ fontSize: 12, fontWeight: 700, color: C.text }}>
                  Parked snapshot — review
                </div>
                <div style={{ fontSize: 10, color: C.textSub,
                  fontFamily: 'ui-monospace, Menlo, Consolas, monospace' }}>
                  session {parkedDetailSid}
                  {parkedDetail?.total != null &&
                    ` · ${parkedDetail.total.toLocaleString()} rows total · showing ${parkedDetail.rows?.length || 0}`}
                </div>
                <div style={{ display: 'flex', gap: 4, marginTop: 6 }}>
                  {[
                    ['alloc',   'Alloc rows',  'ARS_ALLOC_PARKED'],
                    ['listing', 'Listing rows', 'ARS_LISTING_WORKING_PARKED'],
                  ].map(([v, label, hint]) => (
                    <button key={v}
                      onClick={() => switchParkedDetailTab(v)}
                      title={hint}
                      style={{ height: 22, padding: '0 10px', borderRadius: 4,
                        fontSize: 10, fontWeight: 700, cursor: 'pointer',
                        background: parkedDetailWhich === v ? C.primary : '#fff',
                        color:      parkedDetailWhich === v ? '#fff' : C.textSub,
                        border:     `1px solid ${parkedDetailWhich === v ? C.primary : '#e2e8f0'}`,
                      }}>
                      {label}
                    </button>
                  ))}
                </div>
              </div>
              <div style={{ display: 'flex', gap: 6 }}>
                <ApproveBlockHover run={parkedDetailRun}>
                  <button
                    disabled={parkedActionBusy || !canApprove || !!parkedDetailRun?.approve_block}
                    title={parkedDetailRun?.approve_block || canApprove ? undefined : noPerm('Approve')}
                    onClick={() => handleApproveParked(parkedDetailSid)}
                    style={{ height: 28, padding: '0 14px', borderRadius: 6, fontSize: 11,
                      fontWeight: 700, background: C.green, color: '#fff', border: 'none',
                      cursor: parkedActionBusy || !canApprove || parkedDetailRun?.approve_block ? 'not-allowed' : 'pointer',
                      opacity: parkedActionBusy || !canApprove || parkedDetailRun?.approve_block ? 0.5 : 1,
                      ...approveBlockedStyle(parkedDetailRun) }}>
                    {parkedActionKind === 'approve' && parkedActionSid === parkedDetailSid
                      ? 'Approving…' : 'Approve → History (5 tables)'}
                  </button>
                </ApproveBlockHover>
                <button
                  disabled={parkedActionBusy || !canApprove}
                  title={canApprove ? undefined : noPerm('Approve')}
                  onClick={() => handleRejectParked(parkedDetailSid)}
                  style={{ height: 28, padding: '0 14px', borderRadius: 6, fontSize: 11,
                    fontWeight: 700, background: '#fef2f2', color: C.red,
                    border: '1px solid #fecaca',
                    cursor: parkedActionBusy || !canApprove ? 'not-allowed' : 'pointer',
                    opacity: parkedActionBusy || !canApprove ? 0.5 : 1 }}>
                  {parkedActionKind === 'reject' && parkedActionSid === parkedDetailSid
                    ? 'Rejecting…' : 'Reject'}
                </button>
                <button onClick={closeParkedDetail}
                  style={{ height: 28, width: 28, borderRadius: 6, background: '#f1f5f9',
                    border: '1px solid #e2e8f0', cursor: 'pointer',
                    display: 'flex', alignItems: 'center', justifyContent: 'center' }}>
                  <X size={14}/>
                </button>
              </div>
            </div>
            <div style={{ flex: 1, overflow: 'auto', padding: '0 0 8px' }}>
              {parkedDetailLoading && (
                <div style={{ padding: 24, textAlign: 'center', color: C.textSub }}>
                  <Loader2 size={16} className="animate-spin"/> loading rows…
                </div>
              )}
              {!parkedDetailLoading && parkedDetail?.rows?.length > 0 && (
                <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 9 }}>
                  <thead>
                    <tr style={{ background: C.headerBg, position: 'sticky', top: 0, zIndex: 1 }}>
                      {parkedDetail.columns.map(c => (
                        <th key={c} style={{ padding: '5px 6px', textAlign: 'left',
                          borderBottom: '1px solid #e2e8f0', fontWeight: 700, fontSize: 8,
                          color: C.textSub, whiteSpace: 'nowrap', background: C.headerBg }}>
                          {c}
                        </th>
                      ))}
                    </tr>
                  </thead>
                  <tbody>
                    {parkedDetail.rows.map((row, i) => (
                      <tr key={i} style={{ borderBottom: '1px solid #f1f5f9' }}>
                        {parkedDetail.columns.map(c => (
                          <td key={c} style={{ padding: '4px 6px', whiteSpace: 'nowrap',
                            color: C.text, fontFamily: typeof row[c] === 'number'
                              ? 'ui-monospace, Menlo, Consolas, monospace' : 'inherit',
                            textAlign: typeof row[c] === 'number' ? 'right' : 'left' }}>
                            {row[c] === null || row[c] === undefined ? ''
                              : typeof row[c] === 'number' ? row[c].toLocaleString()
                              : String(row[c])}
                          </td>
                        ))}
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}
              {!parkedDetailLoading && !parkedDetail?.rows?.length && (
                <div style={{ padding: 24, textAlign: 'center', color: C.textSub }}>
                  no rows
                </div>
              )}
            </div>
          </div>
        </div>
      )}

      {/* ═══════════ Live Run Dashboard ═══════════ */}
      {(generating || (allocBatchId && allocProgress) || activeJob) && (() => {
        // per_opt is the only allocation engine (2026-07-10 removal).
        const m = { label: 'Per-OPT', color: '#4f46e5', icon: Database }
        // Server-detected stage (from /listing/active-job): listing → alloc → complete.
        // We expand the 3 server states into a 5-step visual breakup so the
        // user sees the natural sub-phases of each stage. Mapping:
        //   server 'listing'  -> first 3 pills (rules → tier → explode) all "in progress"
        //   server 'alloc'    -> 4th pill (waterfall) lit
        //   server 'complete' -> 5th pill (reflect) lit, all prior green
        const STAGES = [
          { key: 'rules',     group: 'listing',  label: 'A1 · Rules' },
          { key: 'tier',      group: 'listing',  label: 'A2 · Tier · Rank' },
          { key: 'explode',   group: 'listing',  label: 'B · Build alloc rows' },
          { key: 'waterfall', group: 'alloc',    label: 'C · Waterfall (per MAJ_CAT)' },
          { key: 'reflect',   group: 'complete', label: 'D · Reflect · Finalise' },
        ]
        const serverStage = activeJob?.stage
                         || (allocProgress
                              ? (allocProgress.pending > 0 || allocProgress.in_progress > 0
                                 ? 'alloc' : 'complete')
                              : (generating ? 'listing' : null))
        const ModeIcon = m.icon
        const isRunning = generating
                       || (allocProgress && (allocProgress.pending > 0 || allocProgress.in_progress > 0))
                       || !!activeJob
        const isComplete = allocProgress
                        && allocProgress.pending === 0 && allocProgress.in_progress === 0
                        && !activeJob
        const pct = allocProgress?.pct ?? 0
        const ageSec = Math.max(0, Math.floor((now - lastUpdate) / 1000))
        // Live elapsed: prefer server-reported elapsed (works even after refresh)
        const elapsedSec = activeJob?.elapsed_sec != null
          ? Math.floor(activeJob.elapsed_sec + (now - lastUpdate) / 1000)
          : null
        const fmtElapsed = (s) => {
          if (s == null) return null
          const m_ = Math.floor(s / 60), sec_ = s % 60
          return m_ > 0 ? `${m_}m ${sec_}s` : `${sec_}s`
        }
        const isAdoptedFromServer = !!activeJob && !generating
        // Completion timestamp from server (when batch finished)
        const completedAt = activeJob?.completed_at || null
        // Store-level progress (from /listing/active-job)
        const storeProg = activeJob?.store_progress || null
        return (
        <div style={{
          background: '#fff',
          border: `1px solid ${isRunning ? `${m.color}55` : C.cardBorder}`,
          borderRadius: 10, padding: '10px 14px',
          boxShadow: isRunning
            ? `0 0 0 1px ${m.color}22, 0 2px 6px ${m.color}11`
            : '0 1px 3px rgba(0,0,0,0.04)',
        }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
            <div style={{ fontSize: 12, fontWeight: 700, color: C.text,
              display: 'flex', alignItems: 'center', gap: 6 }}>
              <Activity size={14} color={isRunning ? m.color : C.textMuted}/>
              {isAdoptedFromServer ? 'Backend Job (live)' : 'Live Run'}
            </div>
            {/* Mode badge */}
            <div style={{
              display: 'inline-flex', alignItems: 'center', gap: 5,
              padding: '3px 9px', borderRadius: 14, fontSize: 10, fontWeight: 700,
              color: '#fff', background: `linear-gradient(135deg, ${m.color}, ${m.color}cc)`,
              boxShadow: `0 1px 3px ${m.color}55`,
            }}>
              <ModeIcon size={11} className={isRunning ? 'animate-spin' : ''}/>
              {m.label}
              <span style={{ opacity: 0.85 }}>· {parallelWorkers}w</span>
            </div>
            {/* Status pill */}
            <span style={{
              fontSize: 10, fontWeight: 700, padding: '2px 8px', borderRadius: 10,
              color: isComplete ? '#059669' : isRunning ? '#d97706' : C.textMuted,
              background: isComplete ? '#d1fae5' : isRunning ? '#fef3c7' : '#f1f5f9',
              border: `1px solid ${isComplete ? '#a7f3d0' : isRunning ? '#fde68a' : '#e2e8f0'}`,
              display: 'inline-flex', alignItems: 'center', gap: 4,
            }}>
              {isRunning && <Loader2 size={10} className="animate-spin"/>}
              {isComplete ? 'COMPLETE'
                : isAdoptedFromServer ? 'RUNNING (backend)'
                : isRunning ? (allocBatchId ? 'RUNNING' : 'STARTING…')
                : 'IDLE'}
            </span>
            {/* While running: live update ticker. After complete: completion time only. */}
            {!isComplete && isRunning && (
              <span style={{
                fontSize: 10, color: C.textMuted,
                display: 'inline-flex', alignItems: 'center', gap: 3,
              }} title={`Last poll: ${fmtTime(lastUpdate)}`}>
                <Clock size={10}/>
                updated {ageSec}s ago
              </span>
            )}
            <div style={{ flex: 1 }}/>
            {isComplete && completedAt ? (
              <span style={{ fontSize: 10, color: C.textMuted, display: 'inline-flex', alignItems: 'center', gap: 4 }}>
                <Clock size={10}/>
                completed <strong style={{ color: C.text }}>{fmtDateTime(completedAt)}</strong>
              </span>
            ) : elapsedSec != null && (
              <span style={{ fontSize: 10, color: C.textMuted }}>
                elapsed <strong style={{ color: C.text }}>{fmtElapsed(elapsedSec)}</strong>
              </span>
            )}
            {allocBatchId && (
              <span style={{ fontSize: 10, color: C.textMuted }}>
                session <code style={{ background: '#f1f5f9', padding: '1px 4px', borderRadius: 3 }}>{allocBatchId}</code>
              </span>
            )}
            {/* Cancel button — only useful while a batch is genuinely active */}
            {isRunning && allocBatchId && !generating && canRun && (
              <button onClick={handleCancelBatch} disabled={cancellingBatch}
                title="Mark all PENDING/IN_PROGRESS rows as FAILED"
                style={{
                  height: 24, padding: '0 10px', borderRadius: 5, fontSize: 10, fontWeight: 700,
                  color: '#fff', cursor: cancellingBatch ? 'not-allowed' : 'pointer',
                  background: cancellingBatch ? '#94a3b8' : 'linear-gradient(135deg, #dc2626, #b91c1c)',
                  border: 'none', display: 'inline-flex', alignItems: 'center', gap: 4,
                }}>
                <Square size={10}/> {cancellingBatch ? 'Cancelling…' : 'Cancel batch'}
              </button>
            )}
          </div>

          {/* Stage strip — 5 pills mapped to 3 server-side groups */}
          {serverStage && (() => {
            const groupOrder = { listing: 0, alloc: 1, complete: 2 }
            const sgIdx = groupOrder[serverStage] ?? 0
            return (
              <div style={{ display: 'flex', gap: 4, marginTop: 8, alignItems: 'center' }}>
                {STAGES.map((st) => {
                  const stIdx = groupOrder[st.group] ?? 0
                  const reached = stIdx < sgIdx
                  const current = stIdx === sgIdx && serverStage !== 'complete'
                  const allDone = serverStage === 'complete'
                  const isDone = allDone || reached
                  return (
                    <div key={st.key} style={{
                      flex: 1, height: 24, borderRadius: 4,
                      display: 'flex', alignItems: 'center', justifyContent: 'center',
                      fontSize: 9, fontWeight: 700, letterSpacing: '.03em',
                      color: current || isDone ? '#fff' : C.textMuted,
                      background: current
                        ? `linear-gradient(135deg, ${m.color}, ${m.color}bb)`
                        : isDone ? '#10b981' : '#f1f5f9',
                      border: `1px solid ${current ? m.color : isDone ? '#10b981' : '#e2e8f0'}`,
                    }}>
                      {current && <Loader2 size={9} className="animate-spin" style={{ marginRight: 4 }}/>}
                      {st.label}
                    </div>
                  )
                })}
              </div>
            )
          })()}
          {/* Single combined progress bar.
              Threshold = MAJ_CAT × STORE (e.g. 10 × 300 = 3000 work-units).
              Each completed MAJ_CAT covers all stores, so combined % is the
              same as MAJ_CAT %; only the percentage is shown — no values. */}
          {(() => {
            const mcDone  = allocProgress?.done  ?? 0
            const mcTotal = allocProgress?.total ?? 0
            const stTotal = storeProg?.total ?? 0
            const totalUnits = mcTotal * stTotal
            const doneUnits  = mcDone  * stTotal
            const combinedPct = totalUnits > 0
              ? Math.round(1000 * doneUnits / totalUnits) / 10
              : 0
            const failed = (allocProgress?.failed ?? 0) > 0
            return (
              <div style={{ marginTop: 8 }}>
                <div style={{ height: 16, background: '#f1f5f9', borderRadius: 6,
                  overflow: 'hidden', position: 'relative' }}>
                  <div style={{
                    height: '100%',
                    width: totalUnits > 0
                      ? `${Math.max(0, Math.min(100, combinedPct))}%`
                      : (generating ? '100%' : '0%'),
                    background: totalUnits > 0
                      ? (failed
                          ? 'linear-gradient(90deg, #f59e0b, #d97706)'
                          : `linear-gradient(90deg, ${m.color}, ${m.color}aa)`)
                      : `linear-gradient(90deg, ${m.color}, ${m.color}aa)`,
                    transition: 'width 0.4s ease',
                  }}/>
                  <div style={{ position: 'absolute', inset: 0,
                    display: 'flex', alignItems: 'center', justifyContent: 'center',
                    fontSize: 13, fontWeight: 900, color: '#dc2626',
                    letterSpacing: '.04em',
                    textShadow: '0 0 4px rgba(255,255,255,0.9), 0 0 2px rgba(255,255,255,0.9)' }}>
                    {totalUnits > 0
                      ? `${combinedPct}%`
                      : (generating ? 'preparing…'
                        : (isComplete ? 'no MAJ_CATs queued' : ''))}
                  </div>
                </div>
              </div>
            )
          })()}
          {/* Counts row — only show when the queue was actually seeded
              (i.e. an allocation run, not listing-only). For listing-only
              runs we show a one-line explainer instead of all-zeros counts. */}
          {allocProgress && allocProgress.total > 0 ? (
            <div style={{ display: 'flex', gap: 14, marginTop: 6, fontSize: 11, flexWrap: 'wrap' }}>
              <span style={{ color: C.textMuted }}>
                Pending <strong style={{ color: C.text }}>{allocProgress.pending}</strong>
              </span>
              <span style={{ color: C.textMuted }}>
                In progress <strong style={{ color: C.text }}>{allocProgress.in_progress}</strong>
              </span>
              <span style={{ color: '#10b981' }}>
                Done <strong>{allocProgress.done}</strong>
              </span>
              <span style={{ color: allocProgress.failed > 0 ? '#dc2626' : C.textMuted }}>
                Failed <strong>{allocProgress.failed}</strong>
              </span>
              {allocProgress.elapsed_sec != null && (
                <span style={{ color: C.textMuted, marginLeft: 'auto' }}>
                  Elapsed <strong style={{ color: C.text }}>{Math.round(allocProgress.elapsed_sec)}s</strong>
                </span>
              )}
            </div>
          ) : isComplete && allocProgress && allocProgress.total === 0 ? (
            <div style={{ marginTop: 6, fontSize: 11, color: C.textMuted,
              display: 'flex', alignItems: 'center', gap: 6 }}>
              <List size={11} color={m.color}/>
              No MAJ_CATs were queued — Stage B produced 0 alloc rows (check filters or sequential mode)
            </div>
          ) : generating && (
            <div style={{ marginTop: 6, fontSize: 11, color: C.textMuted, display: 'flex', alignItems: 'center', gap: 6 }}>
              <Loader2 size={11} className="animate-spin" color={m.color}/>
              Building listing &amp; preparing allocation queue…
            </div>
          )}
          {/* Failed list + retry button */}
          {allocFailed && allocFailed.length > 0 && (
            <div style={{ marginTop: 10, padding: '8px 10px',
              background: '#fef2f2', border: '1px solid #fecaca',
              borderRadius: 6 }}>
              <div style={{ display: 'flex', alignItems: 'center',
                justifyContent: 'space-between', marginBottom: 6 }}>
                <div style={{ fontSize: 11, fontWeight: 700, color: '#dc2626' }}>
                  Failed MAJ_CATs ({allocFailed.length})
                </div>
                <button onClick={handleRetryFailed} disabled={retryingFailed || generating || !canRun}
                  title={canRun ? undefined : noPerm('Run')}
                  style={{ height: 26, borderRadius: 6, fontSize: 11, fontWeight: 700,
                    color: '#fff', padding: '0 12px',
                    background: retryingFailed || !canRun
                      ? '#94a3b8'
                      : 'linear-gradient(135deg, #f59e0b, #d97706)',
                    border: 'none', cursor: retryingFailed || !canRun ? 'not-allowed' : 'pointer',
                    display: 'flex', alignItems: 'center', gap: 4 }}>
                  {retryingFailed ? 'Retrying...' : 'Retry Failed'}
                </button>
              </div>
              <div style={{ maxHeight: 120, overflowY: 'auto' }}>
                <table style={{ width: '100%', fontSize: 10, borderCollapse: 'collapse' }}>
                  <thead>
                    <tr style={{ color: C.textMuted, textAlign: 'left' }}>
                      <th style={{ padding: '2px 6px' }}>MAJ_CAT</th>
                      <th style={{ padding: '2px 6px' }}>Attempts</th>
                      <th style={{ padding: '2px 6px' }}>Error</th>
                    </tr>
                  </thead>
                  <tbody>
                    {allocFailed.map((f) => (
                      <tr key={f.maj_cat} style={{ borderTop: '1px solid #fee2e2' }}>
                        <td style={{ padding: '2px 6px', fontWeight: 600 }}>{f.maj_cat}</td>
                        <td style={{ padding: '2px 6px' }}>{f.attempts}</td>
                        <td style={{ padding: '2px 6px', color: '#7f1d1d',
                          maxWidth: 600, overflow: 'hidden', textOverflow: 'ellipsis',
                          whiteSpace: 'nowrap' }}>{f.error}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          )}
        </div>
        )
      })()}

      {/* ═══════════ Run Setup (store + MAJ_CAT filters) ═══════════ */}
      <Section id="runsetup" title="Run Setup" icon={Filter}
        hidden={!!hiddenSections.runsetup} onToggle={toggleSection}>
        {/* Option B layout (2026-07-18): two labelled groups — "Scope"
            (store + MAJ_CAT) and "Run dates" (stock + picking). Scope takes
            ~2× the width of Run dates; both wrap to full width on narrow
            screens (flex-basis + wrap). Run dates are information-only,
            stamped onto every allocation output row (ARS_ALLOC_WORKING →
            PARKED → HISTORY) and never used in any calculation. */}
        <div style={{ display: 'flex', flexWrap: 'wrap', gap: 12, alignItems: 'stretch' }}>
          {/* ── Group: Scope ── */}
          <div style={{ flex: '2 1 360px', background: C.statBg, border: `1px solid ${C.cardBorder}`, borderRadius: 12, padding: 10 }}>
            <div style={{ fontSize: 10, fontWeight: 700, letterSpacing: 0.6, textTransform: 'uppercase', color: C.primary, marginBottom: 8, display: 'flex', alignItems: 'center', gap: 5 }}>
              <Filter size={11} color={C.primary}/> Scope
            </div>
            <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(200px, 1fr))', gap: 10 }}>
              <SearchSelect label="Select Store"   items={config?.stores || []}
                labels={config?.store_name_map}
                extra={storeSearchExtra} groups={storeGroups}
                selected={selectedStores}  setSelected={setSelectedStores}
                placeholder="Search store, name, RDC or hub..."/>
              <SearchSelect label="Select MAJ_CAT" items={config?.maj_cats || []}
                extra={majCatSearchExtra} groups={majCatGroups} unit="MAJ_CATs"
                selected={selectedMajCats} setSelected={setSelectedMajCats}
                placeholder="Search MAJ_CAT, SEG, DIV, SUB_DIV or SSN..."/>
            </div>
            {pickingDt && (
              <div style={{ marginTop: 6, fontSize: 9, color: C.textMuted, display: 'flex', alignItems: 'center', gap: 4 }}>
                <Calendar size={10} color={C.textMuted}/>
                Stores auto-loaded from the BDC schedule for {fmtRunDate(pickingDt)}
              </div>
            )}
          </div>
          {/* ── Group: Run dates ── */}
          <div style={{ flex: '1 1 260px', background: C.statBg, border: `1px solid ${C.cardBorder}`, borderRadius: 12, padding: 10 }}>
            <div style={{ fontSize: 10, fontWeight: 700, letterSpacing: 0.6, textTransform: 'uppercase', color: C.primary, marginBottom: 8, display: 'flex', alignItems: 'center', gap: 5 }}>
              <Calendar size={11} color={C.primary}/> Run dates
            </div>
            <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(130px, 1fr))', gap: 10 }}>
              <RunDateField label="Stock Consider Date" required
                value={stockConsiderDt} setValue={setStockConsiderDt}
                hint="Mandatory · defaults to D-1 (yesterday) · info only, not used in calculation"/>
              <RunDateField label="Picking Date" required
                value={pickingDt} setValue={setPickingDt}
                hint="Mandatory · planned picking / dispatch date (blank by default)"/>
            </div>
          </div>
        </div>
      </Section>

      {/* ═══════════ Tunable Parameters (grouped) ═══════════ */}
      <Section id="params" title="Tunable Parameters" icon={Zap}
        hidden={!!hiddenSections.params} onToggle={toggleSection}>
        {/*
          3-column layout (down from 5).  Each column is a flex stack of
          ParamGroups so the 11-control "Allocation Gates" column from the
          legacy 5-col grid is split into "Caps & Growth" (the cap/growth
          knobs) and "Sizing" (size-coverage gates + sec-grid + season),
          with Stock & Excess + Store Ranking stacking in column 1.
        */}
        {/* Banded layout (2026-07-18): three purpose-bands replace the flat
            auto-fit grid so grouping no longer depends on column count.
            Band 1 Run scope (what/where), Band 2 Listing & classification,
            Band 3 Allocation gates. Each band tiles its ParamGroups via an
            inner auto-fit grid. Pure presentation — no control logic changed. */}
        <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>

          {/* ═══════════ Band 1 — Run scope ═══════════ */}
          <div style={{ background: '#faf5ff', border: '1px solid #ede4fb', borderRadius: 8, padding: '10px 12px' }}>
            <div style={{ fontSize: 10, fontWeight: 800, letterSpacing: '.06em', color: '#7c3aed', marginBottom: 10 }}>RUN SCOPE</div>
            <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(180px, 1fr))', gap: 16, alignItems: 'start' }}>

              <ParamGroup title="Run Mode" color="#7c3aed">
                <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 4 }}>
                  {[['listing','Listing only', C.primary],
                    ['full','Full Pipeline', '#7c3aed']].map(([v, l, clr]) => (
                    <button key={v} onClick={() => setRunMode(v)}
                      style={{ ..._btn(runMode===v, clr), height: 26, fontSize: 10 }}>{l}</button>
                  ))}
                </div>
                <div style={{ fontSize: 8.5, color: C.textMuted, lineHeight: 1.3 }}>
                  {runMode === 'full'
                    ? 'MSA → Grid → Listing → Allocation'
                    : 'Listing → Allocation (skip MSA & Grid)'}
                </div>
              </ParamGroup>

              <ParamGroup title="RDC Scope" color={C.primary}>
                <div style={{ display: 'flex', gap: 4, flexWrap: 'wrap' }}>
                  {[['all','All RDCs','See every RDC'],
                    ['own','Own','Auto-detected from selected stores'],
                    ['cross','Cross','Pull stock from other RDCs']].map(([v, l, hint]) => (
                    <button key={v} onClick={() => { setRdcMode(v); setCrossFrom([]) }}
                      title={hint}
                      style={{ ..._btn(rdcMode===v), height: 26, padding: '0 12px', fontSize: 10 }}>{l}</button>
                  ))}
                </div>
                {rdcMode === 'own' && autoRdcs.length > 0 && (
                  <div style={{ display: 'flex', alignItems: 'center', gap: 4, fontSize: 9, flexWrap: 'wrap' }}>
                    <span style={{ color: C.textMuted }}>Detected:</span>
                    {autoRdcs.map(r => <span key={r} style={pillStyle(C.primary)}>{r}</span>)}
                  </div>
                )}
                {rdcMode === 'cross' && otherRdcs.length > 0 && (
                  <div style={{ display: 'flex', alignItems: 'center', gap: 4, fontSize: 9, flexWrap: 'wrap' }}>
                    <span style={{ color: C.textMuted }}>Pull from:</span>
                    {otherRdcs.map(r => {
                      const on = crossFrom.includes(r)
                      return <button key={r}
                        onClick={() => setCrossFrom(p => on ? p.filter(x=>x!==r) : [...p, r])}
                        style={{ ..._btn(on, C.amber), height: 22, fontSize: 9, padding: '0 8px' }}>{r}</button>
                    })}
                  </div>
                )}

                {/* Untagged-store banner — shown in ALL THREE modes (FS-RDC-06).
                    Own/Cross drop these stores silently today because autoRdcs
                    filters out a blank RDC; that is defect D-2's front-end half.
                    Warning only: it never blocks a run or changes the payload. */}
                {untaggedSelected > 0 && (
                  <div style={{ fontSize: 8.5, color: C.amber, lineHeight: 1.35 }}>
                    ⚠ {untaggedSelected} of {selectedStores.length} selected stores have no RDC tag —{' '}
                    {rdcMode === 'all'
                      ? 'sourcing will use the fallback order'
                      : 'these stores are excluded from this run'}
                  </div>
                )}

                {/* Pool composition, so `All RDCs` is visibly different from
                    `Own` BEFORE Generate rather than only in the logs. */}
                {rdcMode === 'all' && (
                  <div style={{ fontSize: 8.5, color: C.textMuted, lineHeight: 1.35 }}>
                    Pool: <b>{(config?.rdcs || []).join(' + ') || '—'} → one pool</b>
                    {untaggedStores > 0 && <> · {untaggedStores} untagged in master</>}
                  </div>
                )}
              </ParamGroup>

              {/* ── RDC Sourcing — progressive disclosure (FS-RDC-06 §B8.2) ──
                  Rendered ONLY for `All RDCs`, the one mode whose sourcing is
                  configurable. Own and Cross never see it. */}
              {rdcMode === 'all' && (
                <ParamGroup title="RDC Sourcing" color={C.amber}>
                  <div style={{ fontSize: 9, color: C.textSub, marginBottom: 2 }}>
                    When one warehouse cannot cover a line:
                  </div>
                  {[
                    ['SPLIT_ALWAYS',     'Split whenever short', 'Take what each warehouse has, in preference order'],
                    ['SINGLE_PREFERRED', 'Single source preferred', 'Prefer one warehouse for the whole line; split only as a last resort'],
                    ['SINGLE_STRICT',    'Strict single source', 'Never split — may REDUCE a line no single warehouse can cover'],
                  ].map(([v, label, hint]) => (
                    <label key={v} title={hint}
                           style={{ display: 'flex', alignItems: 'center', gap: 4, fontSize: 10,
                                    cursor: 'pointer',
                                    color: rdcSplitPolicy === v ? C.amber : C.textSub,
                                    fontWeight: rdcSplitPolicy === v ? 700 : 500 }}>
                      <input type="radio" name="rdc_split_policy"
                             checked={rdcSplitPolicy === v}
                             onChange={() => setRdcSplitPolicy(v)} />
                      {label}{v === 'SINGLE_STRICT' && ' ⚠'}
                    </label>
                  ))}
                  {rdcSplitPolicy === 'SINGLE_STRICT' && (
                    <div style={{ fontSize: 8.5, color: '#dc2626', lineHeight: 1.3 }}>
                      May reduce an allocated line when no single warehouse can cover it.
                    </div>
                  )}
                  <div style={{ display: 'grid', gridTemplateColumns: '1fr auto',
                                alignItems: 'center', gap: 4, marginTop: 2 }}>
                    <span style={{ fontSize: 10, color: C.textSub }}>Max warehouses / line</span>
                    <select value={rdcMaxSplit}
                            onChange={e => setRdcMaxSplit(Number(e.target.value))}
                            style={{ height: 22, fontSize: 10 }}>
                      {[1, 2, 3, 4].map(n => (
                        <option key={n} value={n}>
                          {n}{n === 1 ? ' (= strict)' : ''}
                        </option>
                      ))}
                    </select>
                  </div>
                  <div style={{ fontSize: 8.5, color: C.textMuted, lineHeight: 1.35 }}>
                    Fallback order: <b>{rdcPool.priority || 'largest available first'}</b>
                    {' '}· edit in Settings → Business Rules
                  </div>
                  {/* BR-RDC-12 is not a choice — the hold tracker is keyed on
                      (WERKS, VAR_ART, SZ, ALLOC_TYPE), so two source rows for
                      one hold would collide on the primary key. */}
                  <div style={{ fontSize: 8.5, color: C.textMuted, lineHeight: 1.35 }}>
                    Holds are always sourced from a single warehouse.
                  </div>
                  {(config?.rdcs || []).length <= 2 && rdcMaxSplit >= 2 && (
                    <div style={{ fontSize: 8.5, color: C.textMuted, lineHeight: 1.3 }}>
                      ⓘ Only {(config?.rdcs || []).length} warehouses live — a cap of{' '}
                      {rdcMaxSplit} cannot bind.
                    </div>
                  )}
                </ParamGroup>
              )}

              <ParamGroup title="Run Pool (Fresh / GRT)" color="#7c3aed">
                <div style={{ display: 'grid', gridTemplateColumns: '78px 1fr', alignItems: 'center', gap: 4 }}
                     title="Required. One MSA carries every SLOC as its own column; the run allocates only from SLOCs classified as the chosen pool in ARS_SLOC_SETTINGS. Pend/hold deductions are typed — a GRT approval reduces only the GRT pool.">
                  <span style={{ fontSize: 10, color: allocType ? C.textSub : '#dc2626', fontWeight: allocType ? 500 : 700 }}>Pool *</span>
                  <div style={{ display: 'flex', gap: 12, alignItems: 'center', flexWrap: 'wrap' }}>
                    {[
                      { value: 'FRESH', label: 'Fresh' },
                      { value: 'GRT',   label: 'GRT' },
                    ].map(opt => (
                      <label key={opt.value}
                             style={{ display: 'flex', alignItems: 'center', gap: 4, fontSize: 10,
                                      cursor: 'pointer', color: allocType === opt.value ? '#7c3aed' : C.textSub,
                                      fontWeight: allocType === opt.value ? 700 : 500 }}>
                        <input type="radio" name="alloc_type"
                               checked={allocType === opt.value}
                               onChange={() => {
                                 setAllocType(opt.value)
                                 // Pre-fill Hold Control per pool so a selection
                                 // is never missed (2026-07-18). Still editable
                                 // afterward. FRESH ⇒ skip hold on UPC + GM
                                 // (APP off); GRT ⇒ skip hold on all three.
                                 if (opt.value === 'GRT') {
                                   setSkipHoldUPC(true); setSkipHoldSegApp(true); setSkipHoldSegGm(true)
                                 } else {
                                   setSkipHoldUPC(true); setSkipHoldSegApp(false); setSkipHoldSegGm(true)
                                 }
                               }}
                               style={{ margin: 0, cursor: 'pointer', accentColor: '#7c3aed' }}/>
                        {opt.label}
                      </label>
                    ))}
                  </div>
                </div>
              </ParamGroup>

              <ParamGroup title="Season (SSN)" color="#0891b2">
                <CheckboxGroup label="" items={ssnOptions}
                  selected={selectedSsn} setSelected={setSelectedSsn} color="#0891b2"/>
              </ParamGroup>

              <ParamGroup title="Mix-Line Aggregation" color="#0891b2">
                <div style={{ display: 'flex', gap: 4, flexWrap: 'wrap' }}>
                  {[['st_maj_rng','MAJ + RNG','1 row per store × MAJ_CAT × RNG_SEG'],
                    ['st_maj','MAJ only','1 row per store × MAJ_CAT'],
                    ['each','Each','Keep every MIX line']].map(([v, l, hint]) => (
                    <button key={v} onClick={() => setMixMode(v)} title={hint}
                      style={{ ..._btn(mixMode===v, '#0891b2'), height: 26, padding: '0 12px', fontSize: 10 }}>{l}</button>
                  ))}
                </div>
                <div style={{ fontSize: 8.5, color: C.textMuted, lineHeight: 1.3 }}>
                  {mixMode === 'st_maj_rng' && '1 line per store × MAJ_CAT × range segment (RNG_SEG filled)'}
                  {mixMode === 'st_maj'     && '1 line per store × MAJ_CAT (collapses range segments)'}
                  {mixMode === 'each'       && 'No aggregation — every MIX line preserved'}
                  {' · MIX lines are never allocated, so this changes no shipped pieces'}
                </div>
                <ParamInput label="MIX factor" value={mixFactor} setter={setMixFactor} step={0.1} min={0.5}
                  hint={`${(parseFloat(mixFactor) || 1.2).toFixed(2)}× per slot`}
                  tip="Pieces a MIX slot holds = ACS_D × MIX factor (used from the slot step; today only written on MIX lines as MIX_F). 0.5 to 5. Categories can have their own value."/>
                <button onClick={() => setMixFactorOpen(true)}
                  title="Own MIX factor for some MAJ_CATs; the rest use the value above"
                  style={{ ..._btn(false, '#0891b2'), height: 24, padding: '0 10px', fontSize: 10, alignSelf: 'flex-start' }}>
                  Per category…
                </button>
              </ParamGroup>

              <ParamGroup title="Slot counter" color="#0f766e">
                <div style={{ display: 'flex', gap: 4 }}
                     title="Report only. Counts the slots of every store × MAJ_CAT wall — MIX, L / RL on display, TBC, new options (NL) round by round, NO_SLOT and OPEN — before and after allocation. Nothing it writes changes what ships. Results: Reports › Slot Board.">
                  {[[false, 'Off'], [true, 'On']].map(([v, l]) => (
                    <button key={l} onClick={() => setSlotCounter(v)}
                      style={{ ..._btn(slotCounter === v, '#0f766e'), height: 26, padding: '0 14px', fontSize: 10 }}>{l}</button>
                  ))}
                </div>
                {slotCounter && (<>
                  <div style={{ display: 'grid', gridTemplateColumns: '78px 1fr', alignItems: 'center', gap: 4 }}
                       title="Category = the wall's MJ_OPT_CNT only. Grids = also each counted grid value's own plan (Primary always, Secondary where Grid Hierarchy says 1): a new option whose grid value is full gets NO_SLOT.">
                    <span style={{ fontSize: 10, color: C.textSub }}>Plan</span>
                    <div style={{ display: 'flex', gap: 4 }}>
                      {[['category', 'Category'], ['grids', 'Grids']].map(([v, l]) => (
                        <button key={v} onClick={() => setSlotBasis(v)}
                          style={{ ..._btn(slotBasis === v, '#0f766e'), height: 22, padding: '0 10px', fontSize: 10 }}>{l}</button>
                      ))}
                    </div>
                  </div>
                  {slotBasis === 'grids' && (<>
                    <div style={{ display: 'grid', gridTemplateColumns: '78px 1fr', alignItems: 'center', gap: 4 }}
                         title="A grid value whose plan is 0: Skip = no limit from it; Full = it has no room.">
                      <span style={{ fontSize: 10, color: C.textSub }}>Plan 0</span>
                      <div style={{ display: 'flex', gap: 4 }}>
                        {[['skip', 'Skip'], ['full', 'Full']].map(([v, l]) => (
                          <button key={v} onClick={() => setSlotPlanZero(v)}
                            style={{ ..._btn(slotPlanZero === v, '#0f766e'), height: 22, padding: '0 10px', fontSize: 10 }}>{l}</button>
                        ))}
                      </div>
                    </div>
                    <label style={{ display: 'flex', alignItems: 'center', gap: 6, fontSize: 10, color: C.textSub, cursor: 'pointer' }}
                           title="Each grid value's plan grows by the sec-cap growth matrix band of its CONT % (Settings › Sec-cap growth).">
                      <input type="checkbox" checked={slotOptionGrowth} onChange={e => setSlotOptionGrowth(e.target.checked)}
                             style={{ margin: 0, accentColor: '#0f766e' }}/>
                      Option growth (matrix)
                    </label>
                  </>)}
                  <div style={{ display: 'grid', gridTemplateColumns: '78px 1fr', alignItems: 'center', gap: 4 }}
                       title="L / RL slots: Fill = the displays its pieces fill; I_ROD = one slot per I_ROD.">
                    <span style={{ fontSize: 10, color: C.textSub }}>L / RL</span>
                    <div style={{ display: 'flex', gap: 4 }}>
                      {[['fill', 'Fill'], ['irod', 'I_ROD']].map(([v, l]) => (
                        <button key={v} onClick={() => setSlotLiveRule(v)}
                          style={{ ..._btn(slotLiveRule === v, '#0f766e'), height: 22, padding: '0 10px', fontSize: 10 }}>{l}</button>
                      ))}
                    </div>
                  </div>
                  <ParamInput label="½ slot from" value={slotHalfFrom} setter={setSlotHalfFrom} step={0.05} min={0}
                    hint={(parseFloat(slotHalfFrom) || 0) > 0 ? `${Math.round((parseFloat(slotHalfFrom) || 0) * 100)}% of ACS_D` : 'off'}
                    tip="A design between this share and the display share (Stock %) of ACS_D takes half a slot (two share one). 0 = off; 0.4 suggested."/>
                </>)}
                <div style={{ fontSize: 8.5, color: C.textMuted, lineHeight: 1.3 }}>
                  Report only · nothing it writes changes what ships · Reports › Slot Board
                </div>
              </ParamGroup>

            </div>
          </div>

          {/* ═══════════ Band 2 — Listing & classification ═══════════ */}
          <div style={{ background: '#f8fafc', border: '1px solid #e2e8f0', borderRadius: 8, padding: '10px 12px' }}>
            <div style={{ fontSize: 10, fontWeight: 800, letterSpacing: '.06em', color: C.textSub, marginBottom: 10 }}>LISTING &amp; CLASSIFICATION</div>
            <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(200px, 1fr))', gap: 16, alignItems: 'start' }}>

              <ParamGroup title="Stock & Excess" color="#0891b2">
                <ParamInput label="Stock %"    value={stockThresholdPct} setter={setStockThresholdPct} step={0.05}
                  hint={`${Math.round(stockThresholdPct*100)}%`}    tip="OPT_TYPE classification: STK ≥ X × ACS_D → RL (else TBC/TBL/MIX). Does NOT affect R07 — see Size Cov % under Sizing."/>
                <ParamInput label="Excess ×"   value={excessMultiplier}  setter={setExcessMultiplier}  step={0.5}
                  hint={`${excessMultiplier}× OPT_MBQ`}             tip="Excess if STK > X × OPT_MBQ"/>
                <ParamInput label="Hold Days"  value={holdDays}          setter={setHoldDays}          step={1}
                  hint={`${holdDays}d`}                             tip="OPT_MBQ_WH hold lookback window"/>
                <ParamInput label="AGE <"      value={ageThreshold}      setter={setAgeThreshold}      step={1}
                  hint={`${ageThreshold}d`}                         tip="Use PER_OPT_SALE if AGE < X days"/>
              </ParamGroup>

              <ParamGroup title="Store Ranking" color={C.blue}>
                <ParamInput label="Req %"  value={reqWeight}   setter={setReqWeight}   step={0.1}
                  hint={`${Math.round(reqWeight*100)}%`}  tip="Weight for OPT_REQ"/>
                <ParamInput label="Fill %" value={fillWeight}  setter={setFillWeight}  step={0.1}
                  hint={`${Math.round(fillWeight*100)}%`} tip="Weight for fill rate"/>
                <ParamInput label="ACS_D"  value={defaultAcsD} setter={setDefaultAcsD} step={1}
                  hint={`def=${defaultAcsD}`}             tip="Default AGE-of-Comparable-Stock fallback"/>
              </ParamGroup>

              <ParamGroup title="Sizing" color={C.amber}>
                <div style={{ display: 'grid', gridTemplateColumns: '78px 1fr', alignItems: 'center', gap: 4 }}
                     title="New options (TBL) are judged by ONE size check — the one picked here; the other is off for the run (its numbers stay saved). CONT % = the sizes in the warehouse must cover enough of the store's size plan. Count = enough of the article's sizes must be in the warehouse (Size Cov % / Min sizes at its turn, and the listing's Stock % size gate TBL_SIZE_LT_60).">
                  <span style={{ fontSize: 10, color: C.textSub }}>Size check</span>
                  <div style={{ display: 'flex', gap: 12, alignItems: 'center' }}>
                    {[
                      { value: 'CONT',  label: 'CONT %' },
                      { value: 'COUNT', label: 'Count' },
                    ].map(opt => (
                      <label key={opt.value}
                             style={{ display: 'flex', alignItems: 'center', gap: 4, fontSize: 10,
                                      cursor: 'pointer', color: tblSizeCheck === opt.value ? C.primary : C.textSub,
                                      fontWeight: tblSizeCheck === opt.value ? 700 : 500 }}>
                        <input type="radio" name="tbl_size_check"
                               checked={tblSizeCheck === opt.value}
                               onChange={() => setTblSizeCheck(opt.value)}
                               style={{ margin: 0, cursor: 'pointer', accentColor: C.primary }}/>
                        {opt.label}
                      </label>
                    ))}
                  </div>
                </div>
                {tblSizeCheck === 'CONT' ? (
                  <ParamInput label="Size CONT %" value={sizeContThreshold} setter={setSizeContThreshold} step={0.05} min={0} max={1}
                    hint={Number(sizeContThreshold) > 0 ? `${Math.round(sizeContThreshold*100)}%` : 'off'}
                    tip="Size CONT% check (R07_SIZE_CONT_LIVE) for new options (TBL): skip when the sizes still in the warehouse at the option's turn cover less than this share of the store's size curve for the MAJ_CAT (its own size plan, else CO); sizes the article lacks count as missing. Size A / NA is a full option. Judged once, before the option's first piece. 0 = off (no size check at all). Skipped options show 'Size CONT% below cap — not dispatched'."/>
                ) : (
                  <>
                    <ParamInput label="Size Cov %" value={sizeThreshold} setter={setSizeThreshold} step={0.05} min={0} max={1}
                      hint={`${Math.round(sizeThreshold*100)}%`}
                      tip="Size count check (R07) at each new option's (TBL) turn: skip when the sizes with warehouse stock ÷ its size rows is below this ratio, or fewer than Min size #. Judged once, before the option's first piece. The listing also holds back new options with stock in less than Stock % of their sizes (TBL_SIZE_LT_60) in this mode."/>
                    <ToggleRow checked={enableMinSize} setChecked={setEnableMinSize}
                      label="Min sizes for TBL" color="#7c3aed"
                      hint="Reject TBL options that have fewer than X distinct sizes"/>
                    {enableMinSize && (
                      <ParamInput label="Min size #" value={minSizeCount} setter={setMinSizeCount} step={1} min={1}
                        hint={`≥ ${minSizeCount} sizes`}/>
                    )}
                  </>
                )}
                <div style={{ display: 'grid', gridTemplateColumns: '78px 1fr', alignItems: 'center', gap: 4 }}
                     title="CONT fallback for SZ_APPLICABLE='N' MAJ_CATs. Always fills so Σ=1 per OPT — one-size categories will never leave 100% unallocated. Applied AFTER the Site + CO ladder. SZ_APPLICABLE='Y' MAJ_CATs are untouched — Rule 3 of the 2026-07-02 spec still holds.">
                  <span style={{ fontSize: 10, color: C.textSub }}>SZ='N' fill</span>
                  <div style={{ display: 'flex', gap: 12, alignItems: 'center' }}>
                    {[
                      { value: 'P4_UNIFORM', label: 'Uniform 1/N' },
                      { value: 'P3_FNL_Q',   label: 'Based on Stock' },
                    ].map(opt => (
                      <label key={opt.value}
                             style={{ display: 'flex', alignItems: 'center', gap: 4, fontSize: 10,
                                      cursor: 'pointer', color: contFallbackMode === opt.value ? C.primary : C.textSub,
                                      fontWeight: contFallbackMode === opt.value ? 700 : 500 }}>
                        <input type="radio" name="cont_fallback_mode"
                               checked={contFallbackMode === opt.value}
                               onChange={() => setContFallbackMode(opt.value)}
                               style={{ margin: 0, cursor: 'pointer', accentColor: C.primary }}/>
                        {opt.label}
                      </label>
                    ))}
                  </div>
                </div>
              </ParamGroup>

            </div>
          </div>

          {/* ═══════════ Band 3 — Allocation gates ═══════════ */}
          <div style={{ background: '#f0fdf9', border: '1px solid #d5f0e5', borderRadius: 8, padding: '10px 12px' }}>
            <div style={{ fontSize: 10, fontWeight: 800, letterSpacing: '.06em', color: C.green, marginBottom: 10 }}>ALLOCATION GATES</div>
            <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(230px, 1fr))', gap: 16, alignItems: 'start' }}>

              <ParamGroup title="Caps & Growth" color={C.green}>
                <ToggleRow checked={priCheckRL}  setChecked={setPriCheckRL}
                  label="PRI ≥ 100% (RL)"  color="#0891b2"
                  hint={priCheckRL
                    ? `ON — RL listed only if PRI_CT% ≥ 100; cap = Grid Growth (${mbqGrowthUseDefault ? 100 : mjReqGrowthPct}%)`
                    : `OFF — RL cap = user-set Dispatch Cap (${rlMbqCapPct}%)`}/>
                {!priCheckRL && (
                  <ParamInput label="RL Cap %" value={rlMbqCapPct} setter={setRlMbqCapPct} step={5} min={50} max={200}
                    hint={`Ship up to ${rlMbqCapPct}% × MJ_MBQ_ORIG`}
                    tip="When PRI ≥ 100% (RL) is OFF, this caps the total RL SHIP_QTY at cap% × MJ_MBQ_ORIG per (WERKS, MAJ_CAT). When the toggle is ON, the RL cap follows the Grid MBQ Growth % (default) instead."/>
                )}
                <ToggleRow checked={priCheckTBC} setChecked={setPriCheckTBC}
                  label="PRI ≥ 100% (TBC)" color="#0891b2"
                  hint={priCheckTBC
                    ? `ON — TBC listed only if PRI_CT% ≥ 100; cap = Grid Growth (${mbqGrowthUseDefault ? 100 : mjReqGrowthPct}%)`
                    : `OFF — TBC cap = user-set Dispatch Cap (${tbcMbqCapPct}%)`}/>
                {!priCheckTBC && (
                  <ParamInput label="TBC Cap %" value={tbcMbqCapPct} setter={setTbcMbqCapPct} step={5} min={50} max={200}
                    hint={`Ship up to ${tbcMbqCapPct}% × MJ_MBQ_ORIG`}
                    tip="When PRI ≥ 100% (TBC) is OFF, this caps the total TBC SHIP_QTY at cap% × MJ_MBQ_ORIG per (WERKS, MAJ_CAT). When the toggle is ON, the TBC cap follows the Grid MBQ Growth % (default) instead."/>
                )}
                <div style={{ display: 'grid', gridTemplateColumns: '78px 1fr', alignItems: 'center', gap: 4 }}
                     title="Applies to both RL and TBC bands. Decides what happens when an OPT's total need exceeds its per-WERKS MBQ budget. COMPLETE: skip whole OPT (or admit a bounded overshoot when the remaining cap covers ≥ half the need), leaving werks_cap for the next OPT in band — preserves rod-completion. SCALED (round-then-shave) was DISABLED 2026-07-17; COMPLETE is the only supported dispatch mode.">
                  <span style={{ fontSize: 10, color: C.textSub }}>Dispatch</span>
                  <div style={{ display: 'flex', gap: 12, alignItems: 'center', flexWrap: 'wrap' }}>
                    {[
                      // SCALED disabled 2026-07-17 (visible but not selectable) —
                      // see backend field_validator _force_complete_dispatch.
                      // COMPLETE is the only mode the engine honors.
                      { value: 'COMPLETE', label: 'Complete (all-or-skip)',        disabled: false },
                      { value: 'SCALED',   label: 'Scaled (round-then-shave) — disabled', disabled: true },
                    ].map(opt => (
                      <label key={opt.value}
                             title={opt.disabled ? 'Disabled 2026-07-17 — COMPLETE is the only supported dispatch mode.' : undefined}
                             style={{ display: 'flex', alignItems: 'center', gap: 4, fontSize: 10,
                                      cursor: opt.disabled ? 'not-allowed' : 'pointer',
                                      opacity: opt.disabled ? 0.45 : 1,
                                      color: (!opt.disabled && dispatchMode === opt.value) ? C.green : C.textSub,
                                      fontWeight: (!opt.disabled && dispatchMode === opt.value) ? 700 : 500 }}>
                        <input type="radio" name="dispatch_mode"
                               disabled={opt.disabled}
                               checked={dispatchMode === opt.value}
                               onChange={() => { if (!opt.disabled) setDispatchMode(opt.value) }}
                               style={{ margin: 0, cursor: opt.disabled ? 'not-allowed' : 'pointer', accentColor: C.green }}/>
                        {opt.label}
                      </label>
                    ))}
                  </div>
                </div>
                <div style={{ display: 'grid', gridTemplateColumns: '78px 1fr', alignItems: 'center', gap: 4 }}
                     title="What the MAJ_CAT need left is compared with — in listing (R09), before each type and after each round (store-broken), in the MAJ_CAT part of the PRI check, and in the TBL gate. Half of display: skip when MAJ_CAT need left is below half the option's display (ACS_D; TBL gate: half its OPT_MBQ) — the rule so far. Half of option need: send the option when its own need is at most 2 × the MAJ_CAT need left, else skip.">
                  <span style={{ fontSize: 10, color: C.textSub }}>MJ need check</span>
                  <div style={{ display: 'flex', gap: 12, alignItems: 'center', flexWrap: 'wrap' }}>
                    {[
                      { value: 'DISPLAY',  label: 'Half of display' },
                      { value: 'OPT_NEED', label: 'Half of option need (2×)' },
                    ].map(opt => (
                      <label key={opt.value}
                             style={{ display: 'flex', alignItems: 'center', gap: 4, fontSize: 10, cursor: 'pointer',
                                      color: mjNeedBasis === opt.value ? C.green : C.textSub,
                                      fontWeight: mjNeedBasis === opt.value ? 700 : 500 }}>
                        <input type="radio" name="mj_need_basis"
                               checked={mjNeedBasis === opt.value}
                               onChange={() => setMjNeedBasis(opt.value)}
                               style={{ margin: 0, cursor: 'pointer', accentColor: C.green }}/>
                        {opt.label}
                      </label>
                    ))}
                  </div>
                  <span/>
                  <span style={{ fontSize: 9, color: C.textSub }}>
                    {mjNeedBasis === 'OPT_NEED'
                      ? 'Send when option need ≤ 2 × MAJ_CAT need left'
                      : 'Skip when MAJ_CAT need left < ½ display'}
                  </span>
                </div>
                <ToggleRow checked={mbqGrowthUseDefault} setChecked={setMbqGrowthUseDefault}
                  label="Use Default 100% (MBQ)" color={C.green}
                  hint={mbqGrowthUseDefault
                    ? "strict cap — MBQ growth disabled"
                    : `All non-pivot grid MBQs → *_MBQ_REV at ${mjReqGrowthPct}% (per MAJ_CAT)`}/>
                {!mbqGrowthUseDefault && (
                  <ParamInput label="Growth %" value={mjReqGrowthPct} setter={setMjReqGrowthPct} step={5} min={100} max={200}
                    hint={`+${mjReqGrowthPct - 100}% headroom (all grids); RL/TBC/TBL caps inherit this %`}
                    tip="Scale every non-pivot grid's MBQ to *_MBQ_REV per MAJ_CAT (MJ + FAB + MICRO_MVGR + M_VND_CD + RNG_SEG …). Multiplier reads *_MBQ_ORIG so re-runs never compound. *_REQ_REV is re-derived as MAX(0, MBQ_REV − STK_TTL); engine consumes the lifted columns via *_MBQ / *_REQ. Sec-cap automatically widens to max(130%, growth%). Per-OPT_TYPE dispatch caps follow this %; override per OPT_TYPE only via the PRI ≥ 100% toggles above."/>
                )}
              </ParamGroup>

              <ParamGroup title="Size Uplift" color="#7c3aed">
                <ToggleRow checked={sizeUplift} setChecked={setSizeUplift}
                  label="Size uplift" color="#7c3aed"
                  hint={sizeUplift
                    ? 'ON — one pass after the TBL step: a design whose sizes cover 40–99 % of the store size plan is lifted to its band (40→60, 60→80, 80→100), in the sizes it has, from warehouse pieces nobody else gets (category need, sec-cap, packs kept). Extra pieces show as SIZE_UPLIFT.'
                    : 'OFF — no uplift (today)'}/>
                {sizeUplift && (
                  <>
                    <div style={{ display: 'grid', gridTemplateColumns: '78px 1fr', alignItems: 'center', gap: 4 }}
                         title="Option types the uplift may lift. Test order: TBL first, then TBC, then RL.">
                      <span style={{ fontSize: 10, color: C.textSub }}>Types</span>
                      <div style={{ display: 'flex', gap: 12, alignItems: 'center' }}>
                        {['RL', 'TBC', 'TBL'].map(t => (
                          <label key={t} style={{ display: 'flex', alignItems: 'center', gap: 4, fontSize: 10, cursor: 'pointer',
                                                  color: sizeUpliftTypes.includes(t) ? '#7c3aed' : C.textSub,
                                                  fontWeight: sizeUpliftTypes.includes(t) ? 700 : 500 }}>
                            <input type="checkbox" checked={sizeUpliftTypes.includes(t)}
                              onChange={() => setSizeUpliftTypes(cur => {
                                const next = cur.includes(t) ? cur.filter(x => x !== t) : [...cur, t]
                                return next.length ? ['RL', 'TBC', 'TBL'].filter(x => next.includes(x)) : cur
                              })}
                              style={{ margin: 0, cursor: 'pointer', accentColor: '#7c3aed' }}/>
                            {t}
                          </label>
                        ))}
                      </div>
                    </div>
                    <div style={{ display: 'grid', gridTemplateColumns: '78px 1fr', alignItems: 'center', gap: 4 }}
                         title="Band rows 'from share-lift to', comma separated. A design whose sizes cover a share from one row's 'from' up to the next row's 'from' is lifted to that row's 'lift to'. Default 0.4-0.6,0.6-0.8,0.8-1 (40→60, 60→80, 80→100). Percent also works: 40-60,60-80,80-100.">
                      <span style={{ fontSize: 10, color: C.textSub }}>Bands</span>
                      <input value={sizeUpliftBands} onChange={e => setSizeUpliftBands(e.target.value)}
                        style={{ height: 24, fontSize: 11, fontWeight: 700, borderRadius: 4, border: '1px solid #e2e8f0',
                                 background: '#f8fafc', padding: '0 6px', width: '100%', boxSizing: 'border-box' }}/>
                    </div>
                    <ParamInput label="Max ×" value={sizeUpliftMax} setter={setSizeUpliftMax} step={0.1} min={1}
                      hint={`never above share × ${(parseFloat(sizeUpliftMax) || 1.5).toFixed(1)}`}
                      tip="Safety limit: the lifted share is never more than the design's share × this (1.5: 40 % → at most 60 %). 1 to 3."/>
                    <button onClick={() => setSizeUpliftOpen(true)}
                      title="Own band rows for some MAJ_CATs; the rest use the bands above"
                      style={{ ..._btn(false, '#7c3aed'), height: 24, padding: '0 10px', fontSize: 10, alignSelf: 'flex-start' }}>
                      Per category…
                    </button>
                  </>
                )}
              </ParamGroup>

              <ParamGroup title="Open-Slot Fill" color="#0f766e">
                <ToggleRow checked={slotFill} setChecked={setSlotFill}
                  label="Fill open slots" color="#0f766e"
                  hint={slotFill
                    ? 'ON — allocation is unchanged while the category need is left. When the need is used up but the store × MAJ_CAT wall still has open slots (counted with the Slot counter settings), one pass after the TBL step sends one display round per open slot to the next new designs in rank that the need stopped. Pieces show as SLOT_FILL.'
                    : 'OFF — allocation stops when the category need is used up (today)'}/>
                {slotFill && (
                  <>
                    <ParamInput label="Max × ACS_D" value={slotFillMaxX} setter={setSlotFillMaxX} step={0.1} min={0}
                      hint={(parseFloat(slotFillMaxX) || 0) > 0
                        ? `a design gets at most ${(parseFloat(slotFillMaxX) || 1.5).toFixed(1)} × ACS_D`
                        : 'one full display round (no limit)'}
                      tip="Pieces one fill design may get: one display round (OPT_MBQ by size, rounded to the pack), given back pack by pack down to this × ACS_D. 0 = the full round. A design that cannot reach display (display % × ACS_D) is not sent."/>
                    <ToggleRow checked={slotFillGridChecks} setChecked={setSlotFillGridChecks}
                      label="Grid checks" color="#0f766e"
                      hint={slotFillGridChecks
                        ? 'ON — range-segment need and sec-cap still apply (all grids but the MAJ_CAT one)'
                        : 'OFF — only size checks, pool, pack and the wall\'s slots'}/>
                  </>
                )}
              </ParamGroup>

              <ParamGroup title="Hold Control" color="#0891b2">
                <ToggleRow checked={skipHoldUPC} setChecked={setSkipHoldUPC}
                  label="Skip hold — UPC stores" color="#dc2626"
                  hint={skipHoldUPC
                    ? 'ON — TBL rows for upcoming (UPC) stores ship like RL/TBC: OPT_MBQ_WH = OPT_MBQ, no warehouse hold parked'
                    : 'OFF — UPC stores follow the normal TBL hold rule (current behavior)'}/>
                <ToggleRow checked={skipHoldSegApp} setChecked={setSkipHoldSegApp}
                  label="Skip hold — APP" color="#dc2626"
                  hint={skipHoldSegApp
                    ? 'ON — no TBL hold for apparel (SEG=APP); rows ship like RL/TBC'
                    : 'OFF — apparel (SEG=APP) TBL rows park warehouse hold normally (current behavior)'}/>
                <ToggleRow checked={skipHoldSegGm} setChecked={setSkipHoldSegGm}
                  label="Skip hold — GM" color="#dc2626"
                  hint={skipHoldSegGm
                    ? 'ON — no TBL hold for general merchandise (SEG=GM); rows ship like RL/TBC'
                    : 'OFF — general merchandise (SEG=GM) TBL rows park warehouse hold normally (current behavior)'}/>
              </ParamGroup>

              <ParamGroup title="Sec-Grid Cap" color={C.primary}>
                <ToggleRow checked={applySecCapInNormal} setChecked={setApplySecCapInNormal}
                  label="Sec-grid Cap" color={C.primary}
                  hint="Per-grid cap: max(0, MBQ_ORIG × cap% − STK_TTL); breach = block. Per-grid % set in Grid Builder."/>
              </ParamGroup>

            </div>
          </div>

        </div>
      </Section>

      {/* ═══════════ Insight tiles + Charts ═══════════ */}
      {summary && (
        <Section id="insights" title="Insights & Charts" icon={BarChart3}
          hidden={!!hiddenSections.insights} onToggle={toggleSection}>
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(130px, 1fr))', gap: 8 }}>
            <InsightTile label="Stores covered"   value={summary.totals?.stores}            accent={C.blue}/>
            <InsightTile label="RDCs"             value={summary.totals?.rdcs}              accent={C.primary}/>
            <InsightTile label="Distinct Options" value={summary.totals?.options}           accent="#0891b2"/>
            <InsightTile label="New Options"      value={summary.totals?.new_options}       accent={C.amber}/>
            <InsightTile label="Avg / Store"      value={avgPerStore}                       accent={C.text}/>
            <InsightTile label="Working rows"     value={summary.working_rows}              accent={C.text}/>
            <InsightTile label="Allocated rows"   value={summary.alloc_rows}                accent={C.green}/>
          </div>

          {slotTotals && (
            <div style={{ display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 10, fontSize: 11, color: C.textSub,
                          background: '#f0fdfa', border: '1px solid #99f6e4', borderRadius: 8, padding: '6px 10px' }}
                 title="Slot counter (report only): slots of every store × MAJ_CAT wall. Free before alloc = plan − MIX − live options on display.">
              <span style={{ fontWeight: 800, color: '#0f766e' }}>SLOTS</span>
              <span>{slotTotals.SLOT_STAGE === 'LISTING' ? 'before allocation' : 'final'} · run {slotTotals.SESSION_ID || '—'} · {Number(slotTotals.WALLS || 0).toLocaleString()} walls</span>
              {[['Plan', 'MJ_SLOT_PLAN'], ['MIX', slotTotals.SLOT_STAGE === 'LISTING' ? 'MJ_SLOT_MIX1' : 'MJ_SLOT_MIX'], ['L', 'MJ_SLOT_L'],
                ['Free before alloc', 'MJ_SLOT_ROOM1'],
                ...(slotTotals.SLOT_STAGE === 'LISTING' ? [] : [['NL', 'MJ_SLOT_NL'], ['NO_SLOT', 'MJ_SLOT_NOSLOT'], ['Open', 'MJ_SLOT_OPEN'], ['Over', 'MJ_SLOT_OVER']])]
                .map(([l, k]) => (
                  <span key={k}>{l} <b style={{ color: C.text, fontVariantNumeric: 'tabular-nums' }}>{Math.round(Number(slotTotals[k] || 0)).toLocaleString()}</b></span>
                ))}
              <button onClick={() => navigate('/reports/slot-board')}
                style={{ ..._btn(false, '#0f766e'), height: 22, padding: '0 10px', fontSize: 10 }}>Slot Board →</button>
            </div>
          )}

          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(320px, 1fr))', gap: 8 }}>
            <ChartCard title="OPT_TYPE Distribution" subtitle="Listing rows split by classification">
              {(h) => optTypeChartData.length > 0 ? (
                <ResponsiveContainer width="100%" height={h}>
                  <PieChart>
                    <Pie data={optTypeChartData} dataKey="value" nameKey="name" cx="50%" cy="50%" outerRadius={80}
                      label={({cx, cy, midAngle, innerRadius, outerRadius, value}) => {
                        const r = innerRadius + (outerRadius - innerRadius) * 0.5
                        const x = cx + r * Math.cos(-midAngle * Math.PI / 180)
                        const y = cy + r * Math.sin(-midAngle * Math.PI / 180)
                        const total = optTypeChartData.reduce((s, e) => s + e.value, 0)
                        const pct = total > 0 ? Math.round(value / total * 100) : 0
                        return <text x={x} y={y} textAnchor="middle" dominantBaseline="central" fontSize={10} fontWeight={700} fill="#fff">{value.toLocaleString()} ({pct}%)</text>
                      }} labelLine={false}>
                      {optTypeChartData.map((entry, i) => (
                        <Cell key={i} fill={entry.color || PIE_COLORS_FALLBACK[i % PIE_COLORS_FALLBACK.length]} />
                      ))}
                    </Pie>
                    <Tooltip formatter={(v) => v.toLocaleString()}/>
                    <Legend />
                  </PieChart>
                </ResponsiveContainer>
              ) : (
                <div style={{ height: 240, display: 'flex', alignItems: 'center', justifyContent: 'center', color: C.textMuted, fontSize: 11 }}>No data</div>
              )}
            </ChartCard>

            <ChartCard title="Allocation Quantity by Type" subtitle="Total units allocated per OPT_TYPE">
              {(h) => allocChartData.length > 0 ? (
                <ResponsiveContainer width="100%" height={h}>
                  <BarChart data={allocChartData}>
                    <CartesianGrid strokeDasharray="3 3" stroke="#f1f5f9"/>
                    <XAxis dataKey="name" fontSize={11} />
                    <YAxis fontSize={11} />
                    <Tooltip formatter={(v) => v.toLocaleString()}/>
                    <Bar dataKey="qty" radius={[4, 4, 0, 0]} label={{ position: 'top', fontSize: 10, fontWeight: 700, fill: '#374151' }}>
                      {allocChartData.map((entry, i) => (
                        <Cell key={i} fill={entry.color || '#4f46e5'} />
                      ))}
                    </Bar>
                  </BarChart>
                </ResponsiveContainer>
              ) : (
                <div style={{ height: 240, display: 'flex', alignItems: 'center', justifyContent: 'center', color: C.textMuted, fontSize: 11 }}>No allocation data</div>
              )}
            </ChartCard>

            <ChartCard title="Allocation by RDC"
              subtitle="Distribution of allocated units across RDCs"
              right={
                <div style={{ fontSize: 10, color: C.textMuted }}>
                  Total: <b style={{ color: C.text }}>{totalAllocQty.toLocaleString()}</b>
                </div>
              }>
              {(h) => summary.by_rdc?.length > 0 && summary.by_rdc.some(r => r.alloc_qty > 0) ? (
                <ResponsiveContainer width="100%" height={h}>
                  <PieChart>
                    <Pie data={summary.by_rdc.filter(r => r.alloc_qty > 0)} dataKey="alloc_qty" nameKey="rdc" cx="50%" cy="50%" outerRadius={80}
                      label={({cx, cy, midAngle, innerRadius, outerRadius, value}) => {
                        const r = innerRadius + (outerRadius - innerRadius) * 0.5
                        const x = cx + r * Math.cos(-midAngle * Math.PI / 180)
                        const y = cy + r * Math.sin(-midAngle * Math.PI / 180)
                        const total = summary.by_rdc.filter(rr => rr.alloc_qty > 0).reduce((s, e) => s + e.alloc_qty, 0)
                        const pct = total > 0 ? Math.round(value / total * 100) : 0
                        return <text x={x} y={y} textAnchor="middle" dominantBaseline="central" fontSize={9} fontWeight={700} fill="#fff">{value.toLocaleString()} ({pct}%)</text>
                      }} labelLine={false}>
                      {summary.by_rdc.filter(r => r.alloc_qty > 0).map((_, i) => (
                        <Cell key={i} fill={['#4f46e5', '#059669', '#d97706', '#2563eb', '#7c3aed', '#06b6d4', '#dc2626', '#ec4899'][i % 8]} />
                      ))}
                    </Pie>
                    <Tooltip formatter={(v) => v.toLocaleString()} />
                    <Legend />
                  </PieChart>
                </ResponsiveContainer>
              ) : (
                <div style={{ height: 240, display: 'flex', alignItems: 'center', justifyContent: 'center', color: C.textMuted, fontSize: 11 }}>No allocation data</div>
              )}
            </ChartCard>

            <ChartCard
              title={`${majcatRankDir === 'top' ? 'Top' : 'Bottom'} ${majcatRankN} MAJ_CATs`}
              subtitle="Allocated qty by major category"
              right={<RankSelector dir={majcatRankDir} setDir={setMajcatRankDir} n={majcatRankN} setN={setMajcatRankN}/>}>
              {(h) => rankedMajCats.length > 0 ? (
                <ResponsiveContainer width="100%" height={h}>
                  <BarChart data={rankedMajCats} layout="vertical" margin={{ top: 5, right: 30, left: 10, bottom: 0 }}>
                    <CartesianGrid strokeDasharray="3 3" stroke="#f1f5f9"/>
                    <XAxis type="number" fontSize={10} />
                    <YAxis type="category" dataKey="maj_cat" fontSize={10} width={90} interval={0}/>
                    <Tooltip formatter={(v) => v.toLocaleString()}/>
                    <Bar dataKey="alloc_qty" fill={majcatRankDir === 'top' ? C.primary : '#9ca3af'} radius={[0, 4, 4, 0]}
                      label={{ position: 'right', fontSize: 9, fontWeight: 700, fill: C.text,
                        formatter: (v) => v.toLocaleString() }}/>
                  </BarChart>
                </ResponsiveContainer>
              ) : (
                <div style={{ height: 240, display: 'flex', alignItems: 'center', justifyContent: 'center', color: C.textMuted, fontSize: 11 }}>No data</div>
              )}
            </ChartCard>

            <ChartCard
              title={`${storeRankDir === 'top' ? 'Top' : 'Bottom'} ${storeRankN} Stores`}
              subtitle="Allocated qty by store (WERKS)"
              right={<RankSelector dir={storeRankDir} setDir={setStoreRankDir} n={storeRankN} setN={setStoreRankN}/>}>
              {(h) => rankedStores.length > 0 ? (
                <ResponsiveContainer width="100%" height={h}>
                  <BarChart data={rankedStores} layout="vertical" margin={{ top: 5, right: 30, left: 10, bottom: 0 }}>
                    <CartesianGrid strokeDasharray="3 3" stroke="#f1f5f9"/>
                    <XAxis type="number" fontSize={10} />
                    <YAxis type="category" dataKey="werks" fontSize={10} width={70} interval={0}/>
                    <Tooltip formatter={(v) => v.toLocaleString()}/>
                    <Bar dataKey="alloc_qty" fill={storeRankDir === 'top' ? '#0891b2' : '#9ca3af'} radius={[0, 4, 4, 0]}
                      label={{ position: 'right', fontSize: 9, fontWeight: 700, fill: C.text,
                        formatter: (v) => v.toLocaleString() }}/>
                  </BarChart>
                </ResponsiveContainer>
              ) : (
                <div style={{ height: 240, display: 'flex', alignItems: 'center', justifyContent: 'center', color: C.textMuted, fontSize: 11 }}>No store-level data</div>
              )}
            </ChartCard>

            <ChartCard title="Store Status (STSTATUS)"
              subtitle="Active store master breakdown"
              right={<div style={{ fontSize: 10, color: C.textMuted }}>
                Total: <b style={{ color: C.text }}>
                  {storeStatusChartData.reduce((s, e) => s + (e.value || 0), 0).toLocaleString()}
                </b>
              </div>}>
              {(h) => storeStatusChartData.length > 0 ? (
                <ResponsiveContainer width="100%" height={h}>
                  <PieChart>
                    <Pie data={storeStatusChartData} dataKey="value" nameKey="name" cx="50%" cy="50%" outerRadius={80}
                      label={({cx, cy, midAngle, innerRadius, outerRadius, value}) => {
                        const r = innerRadius + (outerRadius - innerRadius) * 0.5
                        const x = cx + r * Math.cos(-midAngle * Math.PI / 180)
                        const y = cy + r * Math.sin(-midAngle * Math.PI / 180)
                        const total = storeStatusChartData.reduce((s, e) => s + e.value, 0)
                        const pct = total > 0 ? Math.round(value / total * 100) : 0
                        return <text x={x} y={y} textAnchor="middle" dominantBaseline="central" fontSize={9} fontWeight={700} fill="#fff">{value.toLocaleString()} ({pct}%)</text>
                      }} labelLine={false}>
                      {storeStatusChartData.map((entry, i) => (
                        <Cell key={i} fill={entry.color}/>
                      ))}
                    </Pie>
                    <Tooltip formatter={(v) => v.toLocaleString()}/>
                    <Legend />
                  </PieChart>
                </ResponsiveContainer>
              ) : (
                <div style={{ height: 240, display: 'flex', alignItems: 'center', justifyContent: 'center', color: C.textMuted, fontSize: 11 }}>No status data</div>
              )}
            </ChartCard>

            <ChartCard title="Hold Qty by RDC"
              subtitle="Hold (WH − base) qty reserved per RDC"
              right={
                <div style={{ fontSize: 10, color: C.textMuted }}>
                  Total: <b style={{ color: C.text }}>{totalHoldQty.toLocaleString()}</b>
                </div>
              }>
              {(h) => holdByRdc.some(r => r.hold_qty > 0) ? (
                <ResponsiveContainer width="100%" height={h}>
                  <BarChart data={holdByRdc.filter(r => r.hold_qty > 0)} margin={{ top: 10, right: 10, left: 0, bottom: 0 }}>
                    <CartesianGrid strokeDasharray="3 3" stroke="#f1f5f9"/>
                    <XAxis dataKey="rdc" fontSize={10}/>
                    <YAxis fontSize={10}/>
                    <Tooltip formatter={(v) => v.toLocaleString()}/>
                    <Bar dataKey="hold_qty" fill="#f59e0b" radius={[4, 4, 0, 0]}
                      label={{ position: 'top', fontSize: 10, fontWeight: 700, fill: '#374151',
                        formatter: (v) => v.toLocaleString() }}/>
                  </BarChart>
                </ResponsiveContainer>
              ) : (
                <div style={{ height: 240, display: 'flex', alignItems: 'center', justifyContent: 'center', color: C.textMuted, fontSize: 11 }}>No hold qty</div>
              )}
            </ChartCard>

            {/* Allocation by HUB — joined via store master HUB column */}
            <ChartCard title="Allocation by HUB"
              subtitle="Allocated qty grouped by store hub"
              right={<div style={{ fontSize: 10, color: C.textMuted }}>
                Total: <b style={{ color: C.text }}>
                  {Math.round(hubChartData.reduce((s, e) => s + (e.alloc_qty || 0), 0)).toLocaleString()}
                </b>
              </div>}>
              {(h) => hubChartData.length > 0 ? (
                <ResponsiveContainer width="100%" height={h}>
                  <BarChart data={hubChartData} margin={{ top: 10, right: 10, left: 0, bottom: 0 }}>
                    <CartesianGrid strokeDasharray="3 3" stroke="#f1f5f9"/>
                    <XAxis dataKey="hub" fontSize={10}/>
                    <YAxis fontSize={10}/>
                    <Tooltip formatter={(v) => v.toLocaleString()}/>
                    <Legend />
                    <Bar dataKey="alloc_qty" name="Alloc" fill="#7c3aed" radius={[4, 4, 0, 0]}
                      label={{ position: 'top', fontSize: 10, fontWeight: 700, fill: '#374151',
                        formatter: (v) => v.toLocaleString() }}/>
                    <Bar dataKey="hold_qty" name="Hold" fill="#f59e0b" radius={[4, 4, 0, 0]}/>
                  </BarChart>
                </ResponsiveContainer>
              ) : (
                <div style={{ height: 240, display: 'flex', alignItems: 'center', justifyContent: 'center', color: C.textMuted, fontSize: 11 }}>No hub data — add HUB column to store master</div>
              )}
            </ChartCard>

            {/* Alloc Qty by Season */}
            <ChartCard title="Alloc Qty by Season (SSN)"
              subtitle="Allocated qty grouped by season"
              right={
                <button onClick={() => setExpandedChart('ssn')}
                  style={{ background: 'transparent', border: '1px solid #e2e8f0', borderRadius: 4,
                           padding: '2px 8px', fontSize: 10, cursor: 'pointer', color: C.textSub }}>
                  Expand
                </button>
              }>
              {(h) => (summary?.by_ssn || []).length > 0 ? (
                <ResponsiveContainer width="100%" height={h}>
                  <BarChart data={summary.by_ssn} layout="vertical" margin={{ top: 5, right: 50, left: 10, bottom: 0 }}>
                    <CartesianGrid strokeDasharray="3 3" stroke="#f1f5f9"/>
                    <XAxis type="number" fontSize={10}/>
                    <YAxis type="category" dataKey="ssn" fontSize={10} width={80} interval={0}/>
                    <Tooltip formatter={(v) => v.toLocaleString()}/>
                    <Bar dataKey="alloc_qty" name="Alloc" fill={C.primary} radius={[0, 4, 4, 0]}
                      label={{ position: 'right', fontSize: 9, fontWeight: 700, fill: C.text,
                        formatter: (v) => v.toLocaleString() }}/>
                  </BarChart>
                </ResponsiveContainer>
              ) : (
                <div style={{ height: 240, display: 'flex', alignItems: 'center', justifyContent: 'center', color: C.textMuted, fontSize: 11 }}>No season data</div>
              )}
            </ChartCard>

            {/* Alloc & Hold by Division */}
            <ChartCard title="Alloc & Hold by Division (DIV)"
              subtitle="Allocated and hold qty grouped by division"
              right={
                <button onClick={() => setExpandedChart('div')}
                  style={{ background: 'transparent', border: '1px solid #e2e8f0', borderRadius: 4,
                           padding: '2px 8px', fontSize: 10, cursor: 'pointer', color: C.textSub }}>
                  Expand
                </button>
              }>
              {(h) => (summary?.by_div || []).length > 0 ? (
                <ResponsiveContainer width="100%" height={h}>
                  <BarChart data={summary.by_div} margin={{ top: 10, right: 10, left: 0, bottom: 0 }}>
                    <CartesianGrid strokeDasharray="3 3" stroke="#f1f5f9"/>
                    <XAxis dataKey="div" fontSize={10}/>
                    <YAxis fontSize={10}/>
                    <Tooltip formatter={(v) => v.toLocaleString()}/>
                    <Legend/>
                    <Bar dataKey="alloc_qty" name="Alloc" fill="#7c3aed" radius={[4, 4, 0, 0]}/>
                    <Bar dataKey="hold_qty" name="Hold" fill="#f59e0b" radius={[4, 4, 0, 0]}/>
                  </BarChart>
                </ResponsiveContainer>
              ) : (
                <div style={{ height: 240, display: 'flex', alignItems: 'center', justifyContent: 'center', color: C.textMuted, fontSize: 11 }}>No division data</div>
              )}
            </ChartCard>

            {/* Contribution: stock vs alloc per RDC, filtered by selected MAJ_CAT(s) */}
            <ChartCard title="RDC Stock vs Alloc"
              subtitle={selectedMajCats.length > 0
                ? `${selectedMajCats.length} MAJ_CAT${selectedMajCats.length > 1 ? 's' : ''} selected`
                : 'all MAJ_CATs (select MAJ_CATs to filter)'}
              right={<div style={{ fontSize: 10, color: C.textMuted }}>
                Cont %: <b style={{ color: C.green }}>
                  {(() => {
                    const stk = contribData.reduce((s, r) => s + (r.stock || 0), 0)
                    const alc = contribData.reduce((s, r) => s + (r.alloc || 0), 0)
                    return stk > 0 ? `${Math.round(100 * alc / stk)}%` : '—'
                  })()}
                </b>
              </div>}>
              {(h) => contribData.length > 0 ? (
                <ResponsiveContainer width="100%" height={h}>
                  <BarChart data={contribData} margin={{ top: 10, right: 10, left: 0, bottom: 0 }}>
                    <CartesianGrid strokeDasharray="3 3" stroke="#f1f5f9"/>
                    <XAxis dataKey="rdc" fontSize={10}/>
                    <YAxis fontSize={10}/>
                    <Tooltip formatter={(v) => v.toLocaleString()}/>
                    <Legend />
                    <Bar dataKey="stock" name="Stock" fill="#0891b2" radius={[4, 4, 0, 0]}/>
                    <Bar dataKey="alloc" name="Alloc" fill="#dc2626" radius={[4, 4, 0, 0]}/>
                  </BarChart>
                </ResponsiveContainer>
              ) : (
                <div style={{ height: 240, display: 'flex', alignItems: 'center', justifyContent: 'center', color: C.textMuted, fontSize: 11 }}>
                  {config?.listing_exists ? 'No data for selection' : 'Generate listing first'}
                </div>
              )}
            </ChartCard>
          </div>

          {/* ALLOC_STATUS pill row — only when there's allocation status data */}
          {summary.by_alloc_status && Object.keys(summary.by_alloc_status).length > 0 && (
            <div style={{ ..._card, display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap', padding: '8px 12px' }}>
              <div style={{ ..._lbl, marginBottom: 0 }}>ALLOC_STATUS</div>
              {Object.entries(summary.by_alloc_status).map(([s, n]) => (
                <span key={s} style={statusPillStyle(s)}>
                  {s}: <b>{(n||0).toLocaleString()}</b>
                </span>
              ))}
            </div>
          )}
        </Section>
      )}

      {/* ═══════════ Preview Table ═══════════ */}
      <div style={{ background: C.card, border: `1px solid ${C.cardBorder}`, borderRadius: 10, overflow: 'hidden', boxShadow: '0 1px 3px rgba(0,0,0,0.04)' }}>
        <div style={{ padding: '8px 12px', background: C.headerBg, borderBottom: `1px solid ${C.cardBorder}`,
          display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
            <Eye size={13} color={C.textSub}/>
            {[['working', 'Working', C.green], ['listing', 'Full Listing', C.primary], ['alloc', 'Alloc', C.amber]].map(([v, l, clr]) => (
              <button key={v}
                onClick={() => { setPreviewTable(v); setColFilters({}); loadPreview(1, {}, undefined, v) }}
                style={{ height: 24, fontSize: 10, fontWeight: 700, borderRadius: 4, padding: '0 10px', cursor: 'pointer',
                  background: previewTable === v ? clr : '#fff',
                  color: previewTable === v ? '#fff' : C.textSub,
                  border: `1px solid ${previewTable === v ? clr : '#e2e8f0'}` }}>
                {l}
              </button>
            ))}
            {preview && <span style={{ fontSize: 10, color: C.textMuted, marginLeft: 4 }}>({preview.total.toLocaleString()} rows)</span>}
          </div>
          <div style={{ display: 'flex', gap: 6, alignItems: 'center', flexWrap: 'wrap' }}>
            <div style={{ position: 'relative' }}>
              <Search size={11} style={{ position: 'absolute', left: 6, top: 6, color: C.textMuted, pointerEvents: 'none' }}/>
              <input value={globalSearch}
                onChange={e => setGlobalSearch(e.target.value)}
                onKeyDown={e => { if (e.key === 'Enter') loadPreview(1, undefined, globalSearch) }}
                placeholder="Search all columns..."
                style={{ height: 24, width: 220, fontSize: 10, padding: '0 6px 0 22', borderRadius: 4,
                  border: `1px solid ${globalSearch ? C.primaryBd : '#e2e8f0'}`,
                  background: globalSearch ? '#eff6ff' : '#fff', outline: 'none' }}/>
            </div>
            <select value={previewPageSize}
              onChange={e => setPreviewPageSize(parseInt(e.target.value, 10))}
              style={{ height: 24, fontSize: 10, borderRadius: 3, border: '1px solid #e2e8f0', padding: '0 4px' }}>
              {[50, 100, 200, 500, 1000, 2000, 5000].map(n => (
                <option key={n} value={n}>{n} rows</option>
              ))}
            </select>
            {hasColFilters && (
              <button onClick={clearAllFilters}
                style={{ height: 24, padding: '0 8px', borderRadius: 3, fontSize: 9, fontWeight: 600,
                  background: '#fef2f2', color: C.red, border: '1px solid #fecaca', cursor: 'pointer',
                  display: 'flex', alignItems: 'center', gap: 3 }}>
                <X size={9}/> Clear Filters
              </button>
            )}
            <button onClick={() => loadPreview(1)} disabled={loading}
              style={{ height: 24, padding: '0 10px', borderRadius: 3, fontSize: 10, fontWeight: 700,
                background: C.primary, color: '#fff', border: 'none', cursor: 'pointer',
                display: 'flex', alignItems: 'center', gap: 4 }}>
              {loading ? <Loader2 size={10} className="animate-spin"/> : <RefreshCw size={10}/>} Fetch
            </button>
            <button onClick={() => setPreviewExpanded(e => !e)}
              style={{ height: 24, padding: '0 10px', borderRadius: 3, fontSize: 10, fontWeight: 600,
                background: previewExpanded ? '#f0fdf4' : '#f8fafc', color: previewExpanded ? '#059669' : C.textSub,
                border: `1px solid ${previewExpanded ? '#bbf7d0' : '#e2e8f0'}`, cursor: 'pointer' }}>
              {previewExpanded ? 'Collapse' : 'Expand'}
            </button>
          </div>
        </div>

        {preview?.data?.length > 0 ? (
          <>
            <div style={{ overflowX: 'auto', maxHeight: previewExpanded ? 'calc(100vh - 350px)' : '400px' }}>
              <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 9 }}>
                <thead>
                  <tr style={{ background: C.headerBg }}>
                    {preview.columns.map(col => (
                      <th key={col} style={{ padding: '5px 6px', textAlign: col === 'IS_NEW' ? 'center' : 'left',
                        borderBottom: '1px solid #e2e8f0', fontWeight: 700, fontSize: 8,
                        color: C.textSub, whiteSpace: 'nowrap', position: 'sticky', top: 0, background: C.headerBg, zIndex: 2 }}>
                        {col}
                      </th>
                    ))}
                  </tr>
                  <tr style={{ background: '#f1f5f9' }}>
                    {preview.columns.map(col => (
                      <th key={`f-${col}`} style={{ padding: '2px 2px', borderBottom: '1px solid #e2e8f0',
                        position: 'sticky', top: 23, background: '#f1f5f9', zIndex: 2 }}>
                        <div style={{ position: 'relative' }}>
                          <Filter size={7} style={{ position: 'absolute', left: 2, top: 5, color: colFilters[col] ? C.primary : '#cbd5e1', pointerEvents: 'none' }}/>
                          <input
                            value={colFilters[col] || ''}
                            onChange={e => setColFilters(prev => ({ ...prev, [col]: e.target.value }))}
                            onKeyDown={handleFilterKeyDown}
                            style={{ width: '100%', minWidth: 30, height: 18, fontSize: 8, padding: '0 3px 0 12',
                              border: `1px solid ${colFilters[col] ? C.primaryBd : '#e2e8f0'}`, borderRadius: 2,
                              outline: 'none', background: colFilters[col] ? '#eff6ff' : '#fff', boxSizing: 'border-box' }}
                          />
                        </div>
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {preview.data.map((row, i) => (
                    <tr key={i} style={{ background: row.ELIG_FLAG === 0 ? '#fef2f2' : row.IS_NEW ? '#fffbeb' : i % 2 ? '#fafbfc' : '#fff' }}>
                      {preview.columns.map(col => (
                        <td key={col} style={{ padding: '3px 6px', borderBottom: '1px solid #f1f5f9',
                          whiteSpace: 'nowrap', fontFamily: typeof row[col] === 'number' ? 'monospace' : 'inherit',
                          textAlign: col === 'IS_NEW' || col === 'ELIG_FLAG' ? 'center' : typeof row[col] === 'number' ? 'right' : 'left',
                          color: col === 'IS_NEW' ? (row[col] ? C.amber : C.green)
                            : col === 'OPT_TYPE' ? (row[col] === 'RL' ? C.green : row[col] === 'NL' ? C.amber : row[col] === 'MIX-L' ? C.red : C.textMuted)
                            : col === 'ELIG_FLAG' ? (row[col] ? C.green : C.red)
                            : col === 'ELIG_REASON' ? (row[col] === 'OK' || row[col] == null ? C.textMuted : C.red)
                            : C.text,
                          fontWeight: col === 'IS_NEW' || col === 'OPT_TYPE' || col === 'ELIG_FLAG' || col === 'ELIG_REASON' ? 700 : 400 }}>
                          {col === 'IS_NEW' ? (row[col] ? 'NEW' : 'OK')
                            : col === 'OPT_TYPE' ? (row[col] || '-')
                            : col === 'ELIG_FLAG' ? (row[col] ? '✓' : '✗')
                            : col === 'ELIG_REASON' ? (row[col] || '-')
                            : col === 'GEN_ART_NUMBER' || col === 'ARTICLE_NUMBER' || col === 'MATNR'
                              ? row[col] ?? ''
                            : typeof row[col] === 'number'
                              ? (col.toUpperCase().includes('CONT') ? row[col].toFixed(4)
                                : col.toUpperCase().includes('SAL') || col.toUpperCase().includes('SALE') ? row[col].toFixed(2)
                                : Math.round(row[col]).toLocaleString())
                            : row[col] ?? ''}
                        </td>
                      ))}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <div style={{ padding: '6px 12px', borderTop: '1px solid #e2e8f0', display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
              <span style={{ fontSize: 10, color: C.textMuted }}>
                Page {previewPage} of {totalPages} ({preview.total.toLocaleString()} rows)
              </span>
              <div style={{ display: 'flex', gap: 4 }}>
                <button disabled={previewPage <= 1} onClick={() => loadPreview(previewPage - 1)}
                  style={{ height: 24, fontSize: 10, padding: '0 8px', borderRadius: 3, border: '1px solid #e2e8f0',
                    background: '#fff', cursor: 'pointer', display: 'flex', alignItems: 'center', gap: 2,
                    opacity: previewPage <= 1 ? 0.4 : 1 }}>
                  <ChevronLeft size={11}/> Prev
                </button>
                <button disabled={previewPage >= totalPages} onClick={() => loadPreview(previewPage + 1)}
                  style={{ height: 24, fontSize: 10, padding: '0 8px', borderRadius: 3, border: '1px solid #e2e8f0',
                    background: '#fff', cursor: 'pointer', display: 'flex', alignItems: 'center', gap: 2,
                    opacity: previewPage >= totalPages ? 0.4 : 1 }}>
                  Next <ChevronRight size={11}/>
                </button>
              </div>
            </div>
          </>
        ) : (
          <div style={{ padding: 30, textAlign: 'center' }}>
            <Database size={28} style={{ color: '#c7d2fe', margin: '0 auto 8px' }}/>
            <div style={{ fontSize: 12, fontWeight: 600, color: C.textSub }}>
              {config?.listing_exists ? 'Click Fetch to load preview' : 'Generate listing first'}
            </div>
          </div>
        )}
      </div>

      {/* ═══════════ Chart expand modal (SSN / DIV) ═══════════ */}
      {expandedChart && (() => {
        const isSSN = expandedChart === 'ssn'
        const chartData = isSSN ? (summary?.by_ssn || []) : (summary?.by_div || [])
        const title = isSSN ? 'Alloc Qty by Season (SSN)' : 'Alloc & Hold by Division (DIV)'
        return (
          <div onClick={() => setExpandedChart(null)}
            style={{
              position: 'fixed', inset: 0, background: 'rgba(15,23,42,0.55)',
              display: 'flex', alignItems: 'center', justifyContent: 'center',
              zIndex: 1100,
            }}>
            <div onClick={(e) => e.stopPropagation()}
              style={{
                background: '#fff', borderRadius: 10, width: '92vw', maxWidth: 1100,
                maxHeight: '90vh', display: 'flex', flexDirection: 'column',
                boxShadow: '0 16px 48px rgba(0,0,0,0.22)',
              }}>
              <div style={{
                display: 'flex', alignItems: 'center', justifyContent: 'space-between',
                padding: '12px 18px', borderBottom: '1px solid #e2e8f0',
              }}>
                <div>
                  <div style={{ fontSize: 14, fontWeight: 700, color: C.text }}>{title}</div>
                  <div style={{ fontSize: 10, color: C.textMuted, marginTop: 2 }}>
                    {chartData.length} group(s) · total alloc: {chartData.reduce((s, r) => s + (r.alloc_qty || 0), 0).toLocaleString()}
                  </div>
                </div>
                <button onClick={() => setExpandedChart(null)}
                  style={{ background: 'transparent', border: 'none', cursor: 'pointer', padding: 4, color: C.textSub }}>
                  <X size={18}/>
                </button>
              </div>
              <div style={{ flex: 1, padding: '16px 18px', overflowY: 'auto' }}>
                <ResponsiveContainer width="100%" height={Math.max(380, chartData.length * 36)}>
                  {isSSN ? (
                    <BarChart data={chartData} layout="vertical" margin={{ top: 5, right: 80, left: 10, bottom: 0 }}>
                      <CartesianGrid strokeDasharray="3 3" stroke="#f1f5f9"/>
                      <XAxis type="number" fontSize={11}/>
                      <YAxis type="category" dataKey="ssn" fontSize={11} width={100} interval={0}/>
                      <Tooltip formatter={(v) => v.toLocaleString()}/>
                      <Bar dataKey="alloc_qty" name="Alloc" fill={C.primary} radius={[0, 4, 4, 0]}
                        label={{ position: 'right', fontSize: 10, fontWeight: 700, fill: C.text,
                          formatter: (v) => v.toLocaleString() }}/>
                    </BarChart>
                  ) : (
                    <BarChart data={chartData} margin={{ top: 10, right: 10, left: 0, bottom: 40 }}>
                      <CartesianGrid strokeDasharray="3 3" stroke="#f1f5f9"/>
                      <XAxis dataKey="div" fontSize={11} angle={-25} textAnchor="end"/>
                      <YAxis fontSize={11}/>
                      <Tooltip formatter={(v) => v.toLocaleString()}/>
                      <Legend/>
                      <Bar dataKey="alloc_qty" name="Alloc" fill="#7c3aed" radius={[4, 4, 0, 0]}/>
                      <Bar dataKey="hold_qty"  name="Hold"  fill="#f59e0b" radius={[4, 4, 0, 0]}/>
                    </BarChart>
                  )}
                </ResponsiveContainer>
              </div>
            </div>
          </div>
        )
      })()}

      {/* ═══ RDC SPLIT — post-run block (FS-RDC-06 §B8.4) ═══
          Only rendered for a central-pool run; BR-RDC-11 guarantees an
          Own/Cross session produces no split rows, so rdcSplitSummary stays
          null and this disappears entirely.

          These are the figures that tell ops whether clubbing worked. Note
          BOTH warehouse views are shown: "pick by source" is what each
          warehouse physically picks, while the existing MAJ_CAT × RDC modal
          groups on the STORE's warehouse. After clubbing those are different
          questions, and conflating them is how a reviewer ends up approving
          one number while the warehouse receives another. */}
      {rdcSplitSummary && (
        <div style={{ background: C.card, border: `1px solid ${C.cardBorder}`,
                      borderRadius: 8, padding: 12, marginTop: 12 }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 8 }}>
            <span style={{ fontSize: 12, fontWeight: 700, color: C.amber }}>RDC SPLIT</span>
            <span style={{ fontSize: 9, color: C.textMuted }}>
              which warehouse physically ships each line
            </span>
          </div>

          <div style={{ display: 'flex', gap: 16, flexWrap: 'wrap', marginBottom: 8 }}>
            {(rdcSplitSummary.by_rdc || []).map(r => (
              <div key={r.src_rdc} style={{ minWidth: 120 }}>
                <div style={{ fontSize: 9, color: C.textMuted }}>PICK FROM {r.src_rdc}</div>
                <div style={{ fontSize: 16, fontWeight: 700, color: C.primary }}>
                  {Number(r.ship_qty || 0).toLocaleString()}
                </div>
                {Number(r.hold_qty || 0) > 0 && (
                  <div style={{ fontSize: 8.5, color: C.textMuted }}>
                    + {Number(r.hold_qty).toLocaleString()} held
                  </div>
                )}
              </div>
            ))}
          </div>

          <div style={{ display: 'grid',
                        gridTemplateColumns: 'repeat(auto-fit, minmax(150px, 1fr))',
                        gap: 8, fontSize: 10 }}>
            <div>
              <span style={{ color: C.textMuted }}>Cross-shipped </span>
              <b>{Number(rdcSplitSummary.cross_ship_qty || 0).toLocaleString()} pcs</b>
              <span style={{ color: C.textMuted }}>
                {' '}({rdcSplitSummary.cross_ship_pct}%) to {rdcSplitSummary.cross_stores} stores
              </span>
            </div>
            <div>
              <span style={{ color: C.textMuted }}>Split lines </span>
              <b>{Number(rdcSplitSummary.split_lines || 0).toLocaleString()}</b>
              <span style={{ color: C.textMuted }}>
                {' '}of {Number(rdcSplitSummary.alloc_lines || 0).toLocaleString()}
              </span>
            </div>
            {/* With two warehouses and the default policy this MUST be 0 for
                shipments — a non-zero value means quantity was taken away. */}
            <div>
              <span style={{ color: C.textMuted }}>Reduced lines </span>
              <b style={{ color: rdcSplitSummary.reduced_lines > 0 ? '#dc2626' : C.textSub }}>
                {Number(rdcSplitSummary.reduced_lines || 0).toLocaleString()}
              </b>
              {rdcSplitSummary.reduced_lines > 0 && (
                <span style={{ fontSize: 8.5, color: '#dc2626' }}>
                  {' '}({(rdcSplitSummary.reduced_detail || [])
                          .map(d => `${d.reason} ${d.lines_}`).join(', ')})
                </span>
              )}
            </div>
            <div>
              <span style={{ color: C.textMuted }}>Sourced by fallback </span>
              <b>
                {(rdcSplitSummary.by_pref_tier || [])
                  .filter(t => t.pref_tier !== '1')
                  .reduce((a, t) => a + Number(t.ship_qty || 0), 0)
                  .toLocaleString()} pcs
              </b>
            </div>
          </div>

          <div style={{ display: 'flex', gap: 8, marginTop: 10, flexWrap: 'wrap' }}>
            {canExport && ['picklist', 'dispatch', 'cross-ship', 'residual'].map(kind => (
              <button key={kind}
                onClick={() => window.open(
                  `/api/v1/listing/rdc-split/${kind}/${rdcSplitSummary.session_id}`,
                  '_blank')}
                style={{ ..._btn(false), height: 24, fontSize: 9, padding: '0 10px' }}>
                {kind === 'picklist' ? 'Export picklist'
                  : kind === 'dispatch' ? 'Store dispatch'
                  : kind === 'cross-ship' ? 'Cross-ship exposure'
                  : 'Residual by RDC'}
              </button>
            ))}
          </div>
        </div>
      )}

      {/* ═══ MAJ_CAT modal — one row per MAJ_CAT, RDC-wise columns ═══ */}
      {majCatModalOpen && (() => {
        const raw     = summary?.by_maj_cat_rdc || []
        const rdcs    = [...new Set(raw.map(r => r.rdc))].sort()
        const majcats = [...new Set(raw.map(r => r.maj_cat))].sort()
        // Residual FNL_Q = stock − alloc − hold (clamped at 0). REQ_REM = req − alloc
        // (also clamped). Both computed here so the modal stays in sync with
        // whatever the backend returns.
        const residual = c => Math.max(0, (c.stock_avail || 0) - (c.alloc_qty || 0) - (c.hold_qty || 0))
        const reqRem   = c => Math.max(0, (c.req_qty || 0) - (c.alloc_qty || 0))
        // REQ% = ALLOC / REQ × 100 (how much of REQ got filled). FILL% =
        // (STORE_STK + ALLOC) / MBQ × 100 (post-alloc fill rate against MBQ).
        const reqPct  = c => (c.req_qty || 0) > 0 ? (c.alloc_qty || 0) / c.req_qty * 100 : 0
        const fillPct = c => (c.mbq_qty || 0) > 0 ? ((c.store_stk || 0) + (c.alloc_qty || 0)) / c.mbq_qty * 100 : 0
        // lookup[maj_cat][rdc] = {alloc_qty, stock_avail, hold_qty, req_qty, mbq_qty, store_stk, excess_stk}
        const lookup = {}
        raw.forEach(r => {
          if (!lookup[r.maj_cat]) lookup[r.maj_cat] = {}
          lookup[r.maj_cat][r.rdc] = {
            alloc_qty:   r.alloc_qty   || 0,
            stock_avail: r.stock_avail || 0,
            hold_qty:    r.hold_qty    || 0,
            req_qty:     r.req_qty     || 0,
            mbq_qty:     r.mbq_qty     || 0,
            store_stk:   r.store_stk   || 0,
            excess_stk:  r.excess_stk  || 0,
          }
        })
        let rows = majcats.map(mc => {
          const d          = lookup[mc] || {}
          const totalAlloc = rdcs.reduce((s, rdc) => s + (d[rdc]?.alloc_qty   || 0), 0)
          const totalStock = rdcs.reduce((s, rdc) => s + (d[rdc]?.stock_avail || 0), 0)
          const totalHold  = rdcs.reduce((s, rdc) => s + (d[rdc]?.hold_qty    || 0), 0)
          const totalReq   = rdcs.reduce((s, rdc) => s + (d[rdc]?.req_qty     || 0), 0)
          const totalMbq   = rdcs.reduce((s, rdc) => s + (d[rdc]?.mbq_qty     || 0), 0)
          const totalStkS  = rdcs.reduce((s, rdc) => s + (d[rdc]?.store_stk   || 0), 0)
          const totalExcess= rdcs.reduce((s, rdc) => s + (d[rdc]?.excess_stk  || 0), 0)
          const totalFnl   = Math.max(0, totalStock - totalAlloc - totalHold)
          const totalReqRem= Math.max(0, totalReq - totalAlloc)
          const totalPct   = totalStock > 0 ? totalAlloc / totalStock * 100 : 0
          const totalReqPct  = totalReq > 0 ? totalAlloc / totalReq * 100 : 0
          const totalFillPct = totalMbq > 0 ? (totalStkS + totalAlloc) / totalMbq * 100 : 0
          return { maj_cat: mc, d, totalAlloc, totalStock, totalHold, totalReq,
                   totalReqRem, totalFnl, totalPct, totalMbq, totalStkS, totalExcess,
                   totalReqPct, totalFillPct }
        }).filter(r => r.totalAlloc > 0 || r.totalStock > 0 || r.totalReq > 0 || r.totalHold > 0 || r.totalMbq > 0)

        // filter
        if (mcFilter.trim()) {
          rows = rows.filter(r => r.maj_cat.toLowerCase().includes(mcFilter.trim().toLowerCase()))
        }

        // sort
        rows = [...rows].sort((a, b) => {
          let av, bv
          if (mcSortCol === 'maj_cat') { av = a.maj_cat; bv = b.maj_cat }
          else if (mcSortCol === 'totalAlloc') { av = a.totalAlloc; bv = b.totalAlloc }
          else if (mcSortCol === 'totalStock') { av = a.totalStock; bv = b.totalStock }
          else if (mcSortCol === 'totalHold')  { av = a.totalHold;  bv = b.totalHold }
          else if (mcSortCol === 'totalReq')   { av = a.totalReq;   bv = b.totalReq }
          else if (mcSortCol === 'totalReqRem'){ av = a.totalReqRem;bv = b.totalReqRem }
          else if (mcSortCol === 'totalFnl')   { av = a.totalFnl;   bv = b.totalFnl }
          else if (mcSortCol === 'totalPct')     { av = a.totalPct;     bv = b.totalPct }
          else if (mcSortCol === 'totalMbq')     { av = a.totalMbq;     bv = b.totalMbq }
          else if (mcSortCol === 'totalStkS')    { av = a.totalStkS;    bv = b.totalStkS }
          else if (mcSortCol === 'totalExcess')  { av = a.totalExcess;  bv = b.totalExcess }
          else if (mcSortCol === 'totalReqPct')  { av = a.totalReqPct;  bv = b.totalReqPct }
          else if (mcSortCol === 'totalFillPct') { av = a.totalFillPct; bv = b.totalFillPct }
          else if (mcSortCol.startsWith('alloc_')) { const rdc = mcSortCol.slice(6); av = a.d[rdc]?.alloc_qty || 0; bv = b.d[rdc]?.alloc_qty || 0 }
          else if (mcSortCol.startsWith('stock_')) { const rdc = mcSortCol.slice(6); av = a.d[rdc]?.stock_avail || 0; bv = b.d[rdc]?.stock_avail || 0 }
          else if (mcSortCol.startsWith('stkS_'))  { const rdc = mcSortCol.slice(5); av = a.d[rdc]?.store_stk  || 0; bv = b.d[rdc]?.store_stk  || 0 }
          else if (mcSortCol.startsWith('excess_')){ const rdc = mcSortCol.slice(7); av = a.d[rdc]?.excess_stk || 0; bv = b.d[rdc]?.excess_stk || 0 }
          else if (mcSortCol.startsWith('hold_'))  { const rdc = mcSortCol.slice(5); av = a.d[rdc]?.hold_qty   || 0; bv = b.d[rdc]?.hold_qty   || 0 }
          else if (mcSortCol.startsWith('req_'))   { const rdc = mcSortCol.slice(4); av = a.d[rdc]?.req_qty    || 0; bv = b.d[rdc]?.req_qty    || 0 }
          else if (mcSortCol.startsWith('mbq_'))   { const rdc = mcSortCol.slice(4); av = a.d[rdc]?.mbq_qty    || 0; bv = b.d[rdc]?.mbq_qty    || 0 }
          else if (mcSortCol.startsWith('rrem_'))  { const rdc = mcSortCol.slice(5); av = reqRem(a.d[rdc] || {}); bv = reqRem(b.d[rdc] || {}) }
          else if (mcSortCol.startsWith('fnl_'))   { const rdc = mcSortCol.slice(4); av = residual(a.d[rdc] || {}); bv = residual(b.d[rdc] || {}) }
          else if (mcSortCol.startsWith('rpct_'))  { const rdc = mcSortCol.slice(5); av = reqPct(a.d[rdc] || {}); bv = reqPct(b.d[rdc] || {}) }
          else if (mcSortCol.startsWith('fpct_'))  { const rdc = mcSortCol.slice(5); av = fillPct(a.d[rdc] || {}); bv = fillPct(b.d[rdc] || {}) }
          else if (mcSortCol.startsWith('pct_'))   { const rdc = mcSortCol.slice(4);  const ca = a.d[rdc] || {}; const cb = b.d[rdc] || {}; av = ca.stock_avail > 0 ? ca.alloc_qty / ca.stock_avail : 0; bv = cb.stock_avail > 0 ? cb.alloc_qty / cb.stock_avail : 0 }
          else { av = a.totalAlloc; bv = b.totalAlloc }
          if (av === bv) return 0
          if (mcSortCol === 'maj_cat') return mcSortDir === 'asc' ? av.localeCompare(bv) : bv.localeCompare(av)
          return mcSortDir === 'asc' ? av - bv : bv - av
        })

        const grandAlloc = rows.reduce((s, r) => s + r.totalAlloc, 0)
        const grandStock = rows.reduce((s, r) => s + r.totalStock, 0)
        const grandHold  = rows.reduce((s, r) => s + r.totalHold,  0)
        const grandReq   = rows.reduce((s, r) => s + r.totalReq,   0)
        const grandMbq   = rows.reduce((s, r) => s + r.totalMbq,   0)
        const grandStkS  = rows.reduce((s, r) => s + r.totalStkS,  0)
        const grandExcess= rows.reduce((s, r) => s + r.totalExcess,0)
        const grandFnl   = Math.max(0, grandStock - grandAlloc - grandHold)
        const grandReqRem= Math.max(0, grandReq - grandAlloc)
        const grandReqPct  = grandReq > 0 ? grandAlloc / grandReq * 100 : 0
        const grandFillPct = grandMbq > 0 ? (grandStkS + grandAlloc) / grandMbq * 100 : 0

        const exportMajCatExcel = () => {
          // Column order matches the on-screen modal:
          // MBQ, STOCK, STORE_STK, EXCESS_STK, REQ, ALLOC, REQ%, FILL%, REQ_REM, HOLD, MSA_REM, STK%.
          const headers = ['#', 'MAJ_CAT']
          rdcs.forEach(rdc => {
            headers.push(
              `${rdc} MBQ`,        `${rdc} STOCK`,     `${rdc} STORE_STK`,
              `${rdc} EXCESS_STK`, `${rdc} REQ`,       `${rdc} ALLOC`,
              `${rdc} REQ%`,       `${rdc} FILL%`,     `${rdc} REQ_REM`,
              `${rdc} HOLD`,       `${rdc} MSA_REM`,   `${rdc} STK%`,
            )
          })
          headers.push(
            'TOTAL MBQ',        'TOTAL STOCK',     'TOTAL STORE_STK',
            'TOTAL EXCESS_STK', 'TOTAL REQ',       'TOTAL ALLOC',
            'TOTAL REQ%',       'TOTAL FILL%',     'TOTAL REQ_REM',
            'TOTAL HOLD',       'TOTAL MSA_REM',   'TOTAL STK%',
          )
          const data = rows.map((row, i) => {
            const r = { '#': i + 1, MAJ_CAT: row.maj_cat }
            rdcs.forEach(rdc => {
              const cell = row.d[rdc] || { alloc_qty: 0, stock_avail: 0, hold_qty: 0, req_qty: 0, mbq_qty: 0, store_stk: 0, excess_stk: 0 }
              const pct   = cell.stock_avail > 0 ? parseFloat((cell.alloc_qty / cell.stock_avail * 100).toFixed(1)) : 0
              const rpct  = parseFloat(reqPct(cell).toFixed(1))
              const fpct  = parseFloat(fillPct(cell).toFixed(1))
              r[`${rdc} MBQ`]        = cell.mbq_qty
              r[`${rdc} STOCK`]      = cell.stock_avail
              r[`${rdc} STORE_STK`]  = cell.store_stk
              r[`${rdc} EXCESS_STK`] = cell.excess_stk
              r[`${rdc} REQ`]        = cell.req_qty
              r[`${rdc} ALLOC`]      = cell.alloc_qty
              r[`${rdc} REQ%`]       = rpct
              r[`${rdc} FILL%`]      = fpct
              r[`${rdc} REQ_REM`]    = reqRem(cell)
              r[`${rdc} HOLD`]       = cell.hold_qty
              r[`${rdc} MSA_REM`]    = residual(cell)
              r[`${rdc} STK%`]       = pct
            })
            r['TOTAL MBQ']        = row.totalMbq
            r['TOTAL STOCK']      = row.totalStock
            r['TOTAL STORE_STK']  = row.totalStkS
            r['TOTAL EXCESS_STK'] = row.totalExcess
            r['TOTAL REQ']        = row.totalReq
            r['TOTAL ALLOC']      = row.totalAlloc
            r['TOTAL REQ%']       = parseFloat(row.totalReqPct.toFixed(1))
            r['TOTAL FILL%']      = parseFloat(row.totalFillPct.toFixed(1))
            r['TOTAL REQ_REM']    = row.totalReqRem
            r['TOTAL HOLD']       = row.totalHold
            r['TOTAL MSA_REM']    = row.totalFnl
            r['TOTAL STK%']       = row.totalStock > 0 ? parseFloat(row.totalPct.toFixed(1)) : 0
            return r
          })
          // Grand total row
          const grand = { '#': '', MAJ_CAT: 'TOTAL' }
          rdcs.forEach(rdc => {
            const s  = rows.reduce((a, row) => a + (row.d[rdc]?.stock_avail || 0), 0)
            const q  = rows.reduce((a, row) => a + (row.d[rdc]?.alloc_qty  || 0), 0)
            const h  = rows.reduce((a, row) => a + (row.d[rdc]?.hold_qty   || 0), 0)
            const rq = rows.reduce((a, row) => a + (row.d[rdc]?.req_qty    || 0), 0)
            const mb = rows.reduce((a, row) => a + (row.d[rdc]?.mbq_qty    || 0), 0)
            const sk = rows.reduce((a, row) => a + (row.d[rdc]?.store_stk  || 0), 0)
            const ex = rows.reduce((a, row) => a + (row.d[rdc]?.excess_stk || 0), 0)
            grand[`${rdc} MBQ`]        = mb
            grand[`${rdc} STOCK`]      = s
            grand[`${rdc} STORE_STK`]  = sk
            grand[`${rdc} EXCESS_STK`] = ex
            grand[`${rdc} REQ`]        = rq
            grand[`${rdc} ALLOC`]      = q
            grand[`${rdc} REQ%`]       = rq > 0 ? parseFloat((q / rq * 100).toFixed(1)) : 0
            grand[`${rdc} FILL%`]      = mb > 0 ? parseFloat(((sk + q) / mb * 100).toFixed(1)) : 0
            grand[`${rdc} REQ_REM`]    = Math.max(0, rq - q)
            grand[`${rdc} HOLD`]       = h
            grand[`${rdc} MSA_REM`]    = Math.max(0, s - q - h)
            grand[`${rdc} STK%`]       = s > 0 ? parseFloat((q / s * 100).toFixed(1)) : 0
          })
          grand['TOTAL MBQ']        = grandMbq
          grand['TOTAL STOCK']      = grandStock
          grand['TOTAL STORE_STK']  = grandStkS
          grand['TOTAL EXCESS_STK'] = grandExcess
          grand['TOTAL REQ']        = grandReq
          grand['TOTAL ALLOC']      = grandAlloc
          grand['TOTAL REQ%']       = parseFloat(grandReqPct.toFixed(1))
          grand['TOTAL FILL%']      = parseFloat(grandFillPct.toFixed(1))
          grand['TOTAL REQ_REM']    = grandReqRem
          grand['TOTAL HOLD']       = grandHold
          grand['TOTAL MSA_REM']    = grandFnl
          grand['TOTAL STK%']       = grandStock > 0 ? parseFloat((grandAlloc / grandStock * 100).toFixed(1)) : 0
          data.push(grand)
          const ws = XLSX.utils.json_to_sheet(data, { header: headers })
          const wb = XLSX.utils.book_new()
          XLSX.utils.book_append_sheet(wb, ws, 'MAJ_CAT Summary')
          XLSX.writeFile(wb, `majcat_summary_${todayIst()}.xlsx`)
        }

        const thSort = (col, label, style = {}) => {
          const active = mcSortCol === col
          return (
            <th onClick={() => { if (active) setMcSortDir(d => d === 'asc' ? 'desc' : 'asc'); else { setMcSortCol(col); setMcSortDir('desc') } }}
              style={{ cursor: 'pointer', userSelect: 'none', ...style }}>
              {label}{active ? (mcSortDir === 'asc' ? ' ↑' : ' ↓') : ''}
            </th>
          )
        }

        // Per-cell calc popover. metric tells the popover which formula
        // to render; cell carries the values (mbq, stock, alloc, etc.).
        // For STORE_STOCK the popover also fires an async fetch to load
        // the SLOC inventory breakdown.
        const openCalc = (metric, mc, rdc, cell, ev) => {
          ev?.stopPropagation?.()
          const rect = ev?.currentTarget?.getBoundingClientRect?.()
          const anchor = rect ? { x: rect.right, y: rect.bottom } : { x: 0, y: 0 }
          setCalcPopover({ metric, mc, rdc, cell, anchor, sloc: null, slocLoading: false })
          if (metric === 'STORE_STK') {
            setCalcPopover(p => p ? { ...p, slocLoading: true } : p)
            listingAPI.slocBreakdown(mc, rdc || undefined)
              .then(res => setCalcPopover(p => p
                ? { ...p, sloc: res?.data?.data || [], stkTtl: res?.data?.stk_ttl || 0, slocLoading: false }
                : p))
              .catch(() => setCalcPopover(p => p ? { ...p, sloc: [], slocLoading: false } : p))
          }
        }

        // Local alias — pushes to the unified drill stack so the store
        // table renders in the same modal frame instead of opening a
        // separate overlay.
        const openStoreDrill = (mc, rdc) => openStoreDrillNew(mc, rdc)

        // Only render the MAJ_CAT root table when no drill is active.
        // When the user drills (drill.view set), one of the conditional
        // drill modals below renders inside the same frame instead.
        if (drill) return null

        return (
          <div onClick={() => { setMajCatModalOpen(false); setDrill(null) }}
            style={{ position: 'fixed', inset: 0, background: 'rgba(15,23,42,0.45)', display: 'flex', alignItems: 'stretch', justifyContent: 'stretch', zIndex: 1000 }}>
            <div onClick={e => e.stopPropagation()}
              style={{ background: '#fff', width: '100vw', height: '100vh', display: 'flex', flexDirection: 'column' }}>
              <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', padding: '12px 16px', borderBottom: '1px solid #e2e8f0' }}>
                <div>
                  <div style={{ fontSize: 13, fontWeight: 700, color: C.text }}>MAJ_CATs that ran ({rows.length})</div>
                  <div style={{ fontSize: 10, color: C.textMuted, marginTop: 2 }}>
                    Stock {grandStock.toLocaleString()}
                    {grandStkS   > 0 ? ` · STORE_STK ${grandStkS.toLocaleString()}`   : ''}
                    {grandExcess > 0 ? ` · EXCESS ${grandExcess.toLocaleString()}`    : ''}
                    {grandReq    > 0 ? ` · REQ ${grandReq.toLocaleString()}`          : ''}
                    {' '}· ALLOC {grandAlloc.toLocaleString()}
                    {grandReq    > 0 ? ` · REQ% ${grandReqPct.toFixed(1)}%`           : ''}
                    {grandMbq    > 0 ? ` · MBQ ${grandMbq.toLocaleString()} · FILL% ${grandFillPct.toFixed(1)}%` : ''}
                    {grandReqRem > 0 ? ` · REQ_REM ${grandReqRem.toLocaleString()}`   : ''}
                    {grandHold   > 0 ? ` · HOLD ${grandHold.toLocaleString()}`        : ''}
                    {' '}· MSA_REM {grandFnl.toLocaleString()}
                    {grandStock > 0 ? ` · utilisation ${(grandAlloc / grandStock * 100).toFixed(1)}%` : ''}
                  </div>
                </div>
                <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                  <div style={{ position: 'relative' }}>
                    <Search size={12} style={{ position: 'absolute', left: 7, top: '50%', transform: 'translateY(-50%)', color: C.textMuted, pointerEvents: 'none' }} />
                    <input
                      value={mcFilter}
                      onChange={e => setMcFilter(e.target.value)}
                      placeholder="Filter MAJ_CAT…"
                      style={{ paddingLeft: 24, paddingRight: 8, height: 28, fontSize: 11, border: '1px solid #e2e8f0', borderRadius: 6, outline: 'none', width: 160 }}
                    />
                    {mcFilter && <button onClick={() => setMcFilter('')} style={{ position: 'absolute', right: 6, top: '50%', transform: 'translateY(-50%)', background: 'none', border: 'none', cursor: 'pointer', padding: 0, color: C.textMuted }}><X size={10}/></button>}
                  </div>
                  {canExport && (
                    <button onClick={exportMajCatExcel} title="Export to Excel"
                      style={{ display: 'flex', alignItems: 'center', gap: 4, height: 28, padding: '0 10px', fontSize: 11, fontWeight: 600, background: '#16a34a', color: '#fff', border: 'none', borderRadius: 6, cursor: 'pointer' }}>
                      <Download size={12}/> Excel
                    </button>
                  )}
                  <button onClick={() => setMajCatModalOpen(false)} style={{ background: 'transparent', border: 'none', cursor: 'pointer', padding: 4, color: C.textSub }}><X size={16}/></button>
                </div>
              </div>
              <div style={{ overflow: 'auto', padding: '4px 0' }}>
                {rows.length === 0
                  ? <div style={{ padding: 24, textAlign: 'center', fontSize: 11, color: C.textMuted }}>No data available.</div>
                  : (
                  <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 11 }}>
                    <thead style={{ position: 'sticky', top: 0, zIndex: 1 }}>
                      {/* RDC group header */}
                      <tr style={{ background: '#f1f5f9' }}>
                        <th style={{ padding: '4px 10px', textAlign: 'left', width: 28, background: '#f8fafc' }}>#</th>
                        <th style={{ padding: '4px 10px', textAlign: 'left', minWidth: 130, background: '#f8fafc', fontSize: 9, color: C.textSub, letterSpacing: '.04em' }}>MAJ_CAT</th>
                        {rdcs.map(rdc => (
                          <th key={rdc} colSpan={12} style={{ padding: '4px 6px', textAlign: 'center', borderLeft: '1px solid #e2e8f0', fontSize: 9, fontWeight: 700, color: C.text, letterSpacing: '.03em' }}>
                            {rdc}
                          </th>
                        ))}
                        <th colSpan={12} style={{ padding: '4px 6px', textAlign: 'center', borderLeft: '2px solid #cbd5e1', fontSize: 9, color: C.textSub, letterSpacing: '.03em', background: '#f8fafc' }}>TOTAL</th>
                      </tr>
                      {/* Sub-column labels — sortable. Order:
                          MBQ, STOCK, STORE_STK, EXCESS_STK, REQ, ALLOC, REQ%,
                          FILL%, REQ_REM, HOLD, MSA_REM, STK%. */}
                      <tr style={{ background: '#f8fafc', borderBottom: '1px solid #e2e8f0' }}>
                        <th/>
                        {thSort('maj_cat', 'MAJ_CAT', { padding: '3px 10px', textAlign: 'left', fontSize: 8, color: C.textMuted, fontWeight: 400 })}
                        {rdcs.map(rdc => (
                          <React.Fragment key={rdc}>
                            {thSort(`mbq_${rdc}`,    'MBQ',        { padding: '3px 6px', textAlign: 'right', borderLeft: '1px solid #e8edf3', fontSize: 8, color: C.textMuted, fontWeight: 400 })}
                            {thSort(`stock_${rdc}`,  'STOCK',      { padding: '3px 6px', textAlign: 'right', fontSize: 8, color: C.textMuted, fontWeight: 400 })}
                            {thSort(`stkS_${rdc}`,   'STORE_STK',  { padding: '3px 6px', textAlign: 'right', fontSize: 8, color: C.textMuted, fontWeight: 400 })}
                            {thSort(`excess_${rdc}`, 'EXCESS_STK', { padding: '3px 6px', textAlign: 'right', fontSize: 8, color: C.textMuted, fontWeight: 400 })}
                            {thSort(`req_${rdc}`,    'REQ',        { padding: '3px 6px', textAlign: 'right', fontSize: 8, color: C.textMuted, fontWeight: 400 })}
                            {thSort(`alloc_${rdc}`,  'ALLOC',      { padding: '3px 6px', textAlign: 'right', fontSize: 8, color: C.textMuted, fontWeight: 400 })}
                            {thSort(`rpct_${rdc}`,   'REQ%',       { padding: '3px 6px', textAlign: 'right', fontSize: 8, color: C.textMuted, fontWeight: 400, width: 46 })}
                            {thSort(`fpct_${rdc}`,   'FILL%',      { padding: '3px 6px', textAlign: 'right', fontSize: 8, color: C.textMuted, fontWeight: 400, width: 48 })}
                            {thSort(`rrem_${rdc}`,   'REQ_REM',    { padding: '3px 6px', textAlign: 'right', fontSize: 8, color: C.textMuted, fontWeight: 400 })}
                            {thSort(`hold_${rdc}`,   'HOLD',       { padding: '3px 6px', textAlign: 'right', fontSize: 8, color: C.textMuted, fontWeight: 400 })}
                            <th onClick={() => { if (mcSortCol === `fnl_${rdc}`) setMcSortDir(d => d === 'asc' ? 'desc' : 'asc'); else { setMcSortCol(`fnl_${rdc}`); setMcSortDir('desc') } }}
                                title="MSA pool remaining after alloc & hold"
                                style={{ cursor: 'pointer', userSelect: 'none', padding: '3px 6px', textAlign: 'right', fontSize: 8, color: C.textMuted, fontWeight: 400 }}>
                              MSA_REM{mcSortCol === `fnl_${rdc}` ? (mcSortDir === 'asc' ? ' ↑' : ' ↓') : ''}
                            </th>
                            <th onClick={() => { if (mcSortCol === `pct_${rdc}`) setMcSortDir(d => d === 'asc' ? 'desc' : 'asc'); else { setMcSortCol(`pct_${rdc}`); setMcSortDir('desc') } }}
                                title="% of stock consumption (alloc / stock)"
                                style={{ cursor: 'pointer', userSelect: 'none', padding: '3px 6px', textAlign: 'right', fontSize: 8, color: C.textMuted, fontWeight: 400, width: 50 }}>
                              STK%{mcSortCol === `pct_${rdc}` ? (mcSortDir === 'asc' ? ' ↑' : ' ↓') : ''}
                            </th>
                          </React.Fragment>
                        ))}
                        {thSort('totalMbq',     'MBQ',        { padding: '3px 6px', textAlign: 'right', borderLeft: '2px solid #cbd5e1', fontSize: 8, color: C.textMuted, fontWeight: 400 })}
                        {thSort('totalStock',   'STOCK',      { padding: '3px 6px', textAlign: 'right', fontSize: 8, color: C.textMuted, fontWeight: 400 })}
                        {thSort('totalStkS',    'STORE_STK',  { padding: '3px 6px', textAlign: 'right', fontSize: 8, color: C.textMuted, fontWeight: 400 })}
                        {thSort('totalExcess',  'EXCESS_STK', { padding: '3px 6px', textAlign: 'right', fontSize: 8, color: C.textMuted, fontWeight: 400 })}
                        {thSort('totalReq',     'REQ',        { padding: '3px 6px', textAlign: 'right', fontSize: 8, color: C.textMuted, fontWeight: 400 })}
                        {thSort('totalAlloc',   'ALLOC',      { padding: '3px 6px', textAlign: 'right', fontSize: 8, color: C.textMuted, fontWeight: 400 })}
                        {thSort('totalReqPct',  'REQ%',       { padding: '3px 6px', textAlign: 'right', fontSize: 8, color: C.textMuted, fontWeight: 400, width: 46 })}
                        {thSort('totalFillPct', 'FILL%',      { padding: '3px 6px', textAlign: 'right', fontSize: 8, color: C.textMuted, fontWeight: 400, width: 48 })}
                        {thSort('totalReqRem',  'REQ_REM',    { padding: '3px 6px', textAlign: 'right', fontSize: 8, color: C.textMuted, fontWeight: 400 })}
                        {thSort('totalHold',    'HOLD',       { padding: '3px 6px', textAlign: 'right', fontSize: 8, color: C.textMuted, fontWeight: 400 })}
                        <th onClick={() => { if (mcSortCol === 'totalFnl') setMcSortDir(d => d === 'asc' ? 'desc' : 'asc'); else { setMcSortCol('totalFnl'); setMcSortDir('desc') } }}
                            title="MSA pool remaining after alloc & hold"
                            style={{ cursor: 'pointer', userSelect: 'none', padding: '3px 6px', textAlign: 'right', fontSize: 8, color: C.textMuted, fontWeight: 400 }}>
                          MSA_REM{mcSortCol === 'totalFnl' ? (mcSortDir === 'asc' ? ' ↑' : ' ↓') : ''}
                        </th>
                        <th onClick={() => { if (mcSortCol === 'totalPct') setMcSortDir(d => d === 'asc' ? 'desc' : 'asc'); else { setMcSortCol('totalPct'); setMcSortDir('desc') } }}
                            title="% of stock consumption (alloc / stock)"
                            style={{ cursor: 'pointer', userSelect: 'none', padding: '3px 6px', textAlign: 'right', fontSize: 8, color: C.textMuted, fontWeight: 400, width: 50 }}>
                          STK%{mcSortCol === 'totalPct' ? (mcSortDir === 'asc' ? ' ↑' : ' ↓') : ''}
                        </th>
                      </tr>
                    </thead>
                    <tbody>
                      {rows.map((row, i) => {
                        // Cells are clickable — open store drill-down filtered to
                        // (MAJ_CAT, RDC) for per-RDC blocks, or (MAJ_CAT, null)
                        // for TOTAL columns / the MAJ_CAT name itself.
                        const drillStyle = { cursor: 'pointer' }
                        return (
                        <tr key={row.maj_cat} style={{ borderTop: '1px solid #f1f5f9' }}>
                          <td style={{ padding: '5px 10px', color: C.textMuted, fontVariantNumeric: 'tabular-nums' }}>{i + 1}</td>
                          <td onClick={() => openStoreDrill(row.maj_cat, null)}
                              title="Click for store-wise breakdown (all RDCs)"
                              style={{ padding: '5px 10px', fontWeight: 600, color: C.primary, whiteSpace: 'nowrap', cursor: 'pointer', textDecoration: 'underline dotted' }}>
                            {row.maj_cat}
                          </td>
                          {rdcs.map(rdc => {
                            const cell = row.d[rdc] || { alloc_qty: 0, stock_avail: 0, hold_qty: 0, req_qty: 0, mbq_qty: 0, store_stk: 0, excess_stk: 0 }
                            const pct   = cell.stock_avail > 0 ? cell.alloc_qty / cell.stock_avail * 100 : 0
                            const rpct  = reqPct(cell)
                            const fpct  = fillPct(cell)
                            const fnl   = residual(cell)
                            const rrem  = reqRem(cell)
                            const dash  = <span style={{ color: '#d1d5db' }}>—</span>
                            // Per-cell click: each metric opens its own calc popover.
                            const onCalc = (metric) => (e) =>
                              openCalc(metric, row.maj_cat, rdc, cell, e)
                            return (
                              <React.Fragment key={rdc}>
                                <td onClick={onCalc('MBQ')} title="Click for MBQ calc (ACS_D + rate × ALC_D)"
                                    style={{ padding: '5px 6px', textAlign: 'right', color: C.textSub, fontVariantNumeric: 'tabular-nums', borderLeft: '1px solid #f1f5f9', ...drillStyle }}>
                                  {cell.mbq_qty > 0 ? Math.round(cell.mbq_qty).toLocaleString() : dash}
                                </td>
                                <td onClick={onCalc('STOCK')} title="MSA pool stock available for this RDC (Σ FNL_Q across sizes)"
                                    style={{ padding: '5px 6px', textAlign: 'right', color: C.textSub, fontVariantNumeric: 'tabular-nums', ...drillStyle }}>
                                  {cell.stock_avail > 0 ? cell.stock_avail.toLocaleString() : dash}
                                </td>
                                <td onClick={onCalc('STORE_STK')} title="Click for SLOC-wise inventory breakdown"
                                    style={{ padding: '5px 6px', textAlign: 'right', color: C.textSub, fontVariantNumeric: 'tabular-nums', ...drillStyle }}>
                                  {cell.store_stk > 0 ? Math.round(cell.store_stk).toLocaleString() : dash}
                                </td>
                                <td onClick={onCalc('EXCESS')} title="STK_TTL > excess_multiplier × OPT_MBQ"
                                    style={{ padding: '5px 6px', textAlign: 'right', color: cell.excess_stk > 0 ? '#ea580c' : C.textSub, fontVariantNumeric: 'tabular-nums', ...drillStyle }}>
                                  {cell.excess_stk > 0 ? Math.round(cell.excess_stk).toLocaleString() : dash}
                                </td>
                                <td onClick={onCalc('REQ')} title="REQ = max(0, MBQ − STORE_STK)"
                                    style={{ padding: '5px 6px', textAlign: 'right', color: C.textSub, fontVariantNumeric: 'tabular-nums', ...drillStyle }}>
                                  {cell.req_qty > 0 ? Math.round(cell.req_qty).toLocaleString() : dash}
                                </td>
                                <td onClick={onCalc('ALLOC')} title="Click for alloc/hold/fill details"
                                    style={{ padding: '5px 6px', textAlign: 'right', fontVariantNumeric: 'tabular-nums', ...drillStyle }}>
                                  {cell.alloc_qty > 0 ? Math.round(cell.alloc_qty).toLocaleString() : dash}
                                </td>
                                <td onClick={onCalc('ALLOC')} style={{ padding: '5px 6px', textAlign: 'right', fontVariantNumeric: 'tabular-nums', fontSize: 10, color: rpct >= 90 ? '#10b981' : rpct >= 60 ? '#f59e0b' : C.textMuted, ...drillStyle }}>
                                  {cell.req_qty > 0 ? `${rpct.toFixed(0)}%` : dash}
                                </td>
                                <td onClick={onCalc('ALLOC')} style={{ padding: '5px 6px', textAlign: 'right', fontVariantNumeric: 'tabular-nums', fontSize: 10, color: fpct >= 100 ? '#10b981' : fpct >= 70 ? '#f59e0b' : C.textMuted, ...drillStyle }}>
                                  {cell.mbq_qty > 0 ? `${fpct.toFixed(0)}%` : dash}
                                </td>
                                <td onClick={onCalc('REQ_REM')} title="REQ − ALLOC (clamped to 0)"
                                    style={{ padding: '5px 6px', textAlign: 'right', color: C.textSub, fontVariantNumeric: 'tabular-nums', ...drillStyle }}>
                                  {rrem > 0 ? rrem.toLocaleString() : dash}
                                </td>
                                <td onClick={onCalc('ALLOC')} title="Warehouse hold (TBL buffer / RL-TBC from-hold)"
                                    style={{ padding: '5px 6px', textAlign: 'right', color: C.textSub, fontVariantNumeric: 'tabular-nums', ...drillStyle }}>
                                  {cell.hold_qty > 0 ? Math.round(cell.hold_qty).toLocaleString() : dash}
                                </td>
                                <td onClick={onCalc('MSA_REM')} title="MSA pool remaining after alloc & hold"
                                    style={{ padding: '5px 6px', textAlign: 'right', color: C.textSub, fontVariantNumeric: 'tabular-nums', ...drillStyle }}>
                                  {fnl > 0 ? fnl.toLocaleString() : dash}
                                </td>
                                <td onClick={onCalc('ALLOC')} style={{ padding: '5px 6px', textAlign: 'right', fontVariantNumeric: 'tabular-nums', fontSize: 10, color: pct >= 90 ? '#10b981' : pct >= 60 ? '#f59e0b' : C.textMuted, ...drillStyle }}>
                                  {cell.stock_avail > 0 ? `${pct.toFixed(0)}%` : dash}
                                </td>
                              </React.Fragment>
                            )
                          })}
                          {(() => {
                            // Aggregate cell pretending to be a "TOTAL RDC".
                            const totCell = {
                              alloc_qty:   row.totalAlloc,
                              stock_avail: row.totalStock,
                              hold_qty:    row.totalHold,
                              req_qty:     row.totalReq,
                              mbq_qty:     row.totalMbq,
                              store_stk:   row.totalStkS,
                              excess_stk:  row.totalExcess,
                            }
                            const onTotCalc = (metric) => (e) =>
                              openCalc(metric, row.maj_cat, null, totCell, e)
                            const dash = <span style={{ color: '#d1d5db' }}>—</span>
                            return (
                              <React.Fragment>
                                <td onClick={onTotCalc('MBQ')} style={{ padding: '5px 6px', textAlign: 'right', fontVariantNumeric: 'tabular-nums', color: C.textSub, borderLeft: '2px solid #e2e8f0', ...drillStyle }}>
                                  {row.totalMbq > 0 ? row.totalMbq.toLocaleString() : dash}
                                </td>
                                <td onClick={onTotCalc('STOCK')} style={{ padding: '5px 6px', textAlign: 'right', fontVariantNumeric: 'tabular-nums', color: C.textSub, ...drillStyle }}>
                                  {row.totalStock > 0 ? row.totalStock.toLocaleString() : dash}
                                </td>
                                <td onClick={onTotCalc('STORE_STK')} title="Click for SLOC-wise inventory breakdown"
                                    style={{ padding: '5px 6px', textAlign: 'right', fontVariantNumeric: 'tabular-nums', color: C.textSub, ...drillStyle }}>
                                  {row.totalStkS > 0 ? row.totalStkS.toLocaleString() : dash}
                                </td>
                                <td onClick={onTotCalc('EXCESS')} title="Sum of EXCESS_STK from ARS_LISTING"
                                    style={{ padding: '5px 6px', textAlign: 'right', fontVariantNumeric: 'tabular-nums', color: row.totalExcess > 0 ? '#ea580c' : C.textSub, ...drillStyle }}>
                                  {row.totalExcess > 0 ? row.totalExcess.toLocaleString() : dash}
                                </td>
                                <td onClick={onTotCalc('REQ')} style={{ padding: '5px 6px', textAlign: 'right', fontVariantNumeric: 'tabular-nums', color: C.textSub, ...drillStyle }}>
                                  {row.totalReq > 0 ? row.totalReq.toLocaleString() : dash}
                                </td>
                                <td onClick={onTotCalc('ALLOC')} style={{ padding: '5px 6px', textAlign: 'right', fontVariantNumeric: 'tabular-nums', fontWeight: 600, ...drillStyle }}>
                                  {row.totalAlloc.toLocaleString()}
                                </td>
                                <td onClick={onTotCalc('ALLOC')} style={{ padding: '5px 6px', textAlign: 'right', fontVariantNumeric: 'tabular-nums', fontSize: 10, color: row.totalReqPct >= 90 ? '#10b981' : row.totalReqPct >= 60 ? '#f59e0b' : C.textMuted, ...drillStyle }}>
                                  {row.totalReq > 0 ? `${row.totalReqPct.toFixed(0)}%` : dash}
                                </td>
                                <td onClick={onTotCalc('ALLOC')} style={{ padding: '5px 6px', textAlign: 'right', fontVariantNumeric: 'tabular-nums', fontSize: 10, color: row.totalFillPct >= 100 ? '#10b981' : row.totalFillPct >= 70 ? '#f59e0b' : C.textMuted, ...drillStyle }}>
                                  {row.totalMbq > 0 ? `${row.totalFillPct.toFixed(0)}%` : dash}
                                </td>
                                <td onClick={onTotCalc('REQ_REM')} style={{ padding: '5px 6px', textAlign: 'right', fontVariantNumeric: 'tabular-nums', color: C.textSub, ...drillStyle }}>
                                  {row.totalReqRem > 0 ? row.totalReqRem.toLocaleString() : dash}
                                </td>
                                <td onClick={onTotCalc('ALLOC')} style={{ padding: '5px 6px', textAlign: 'right', fontVariantNumeric: 'tabular-nums', color: C.textSub, ...drillStyle }}>
                                  {row.totalHold > 0 ? row.totalHold.toLocaleString() : dash}
                                </td>
                                <td onClick={onTotCalc('MSA_REM')} title="MSA pool remaining after alloc & hold"
                                    style={{ padding: '5px 6px', textAlign: 'right', fontVariantNumeric: 'tabular-nums', color: C.textSub, ...drillStyle }}>
                                  {row.totalFnl > 0 ? row.totalFnl.toLocaleString() : dash}
                                </td>
                                <td onClick={onTotCalc('ALLOC')} style={{ padding: '5px 6px', textAlign: 'right', fontVariantNumeric: 'tabular-nums', fontSize: 10, color: row.totalPct >= 90 ? '#10b981' : row.totalPct >= 60 ? '#f59e0b' : C.textMuted, ...drillStyle }}>
                                  {row.totalStock > 0 ? `${row.totalPct.toFixed(0)}%` : '—'}
                                </td>
                              </React.Fragment>
                            )
                          })()}
                        </tr>
                      )})}
                    </tbody>
                  </table>
                )}
              </div>
            </div>
          </div>
        )
      })()}

      {/* ═══ Store drill-down — per-store breakdown for ONE MAJ_CAT (+ optional RDC) ═══ */}
      {majCatModalOpen && drill?.view === 'store' && (() => {
        const items = [...(storeDrillData || [])]
        const sd = storeDrillSortDir === 'asc' ? 1 : -1
        const reqPctRow  = r => (r.req_qty || 0) > 0 ? (r.alloc_qty || 0) / r.req_qty * 100 : 0
        const fillPctRow = r => (r.mbq_qty || 0) > 0 ? ((r.store_stk || 0) + (r.alloc_qty || 0)) / r.mbq_qty * 100 : 0
        const fnlRow     = r => Math.max(0, (r.store_stk || 0) + (r.alloc_qty || 0) - (r.hold_qty || 0))
        const reqRemRow  = r => Math.max(0, (r.req_qty || 0) - (r.alloc_qty || 0))
        items.sort((a, b) => {
          let av, bv
          if (storeDrillSortCol === 'werks')          { av = a.werks || ''; bv = b.werks || ''; return sd * av.localeCompare(bv) }
          if (storeDrillSortCol === 'req_pct')        { av = reqPctRow(a);  bv = reqPctRow(b) }
          else if (storeDrillSortCol === 'fill_pct')  { av = fillPctRow(a); bv = fillPctRow(b) }
          else if (storeDrillSortCol === 'req_rem')   { av = reqRemRow(a);  bv = reqRemRow(b) }
          else if (storeDrillSortCol === 'fnl_rem')   { av = fnlRow(a);     bv = fnlRow(b) }
          else { av = a[storeDrillSortCol] || 0; bv = b[storeDrillSortCol] || 0 }
          return av === bv ? 0 : sd * (av - bv)
        })
        const tAlloc = items.reduce((s, r) => s + (r.alloc_qty || 0), 0)
        const tHold  = items.reduce((s, r) => s + (r.hold_qty  || 0), 0)
        const tReq   = items.reduce((s, r) => s + (r.req_qty   || 0), 0)
        const tMbq   = items.reduce((s, r) => s + (r.mbq_qty   || 0), 0)
        const tStk   = items.reduce((s, r) => s + (r.store_stk || 0), 0)
        const tReqPct  = tReq > 0 ? tAlloc / tReq * 100 : 0
        const tFillPct = tMbq > 0 ? (tStk + tAlloc) / tMbq * 100 : 0

        const exportDrill = () => {
          // Order matches the parent MAJ_CAT modal:
          // MBQ, STORE_STK, REQ, ALLOC, REQ%, FILL%, REQ_REM, HOLD, FNL_Q_REM.
          const data = items.map((r, i) => ({
            '#': i + 1,
            STORE:        r.werks,
            MBQ:          r.mbq_qty   || 0,
            STORE_STK:    r.store_stk || 0,
            REQ:          r.req_qty   || 0,
            ALLOC:        r.alloc_qty || 0,
            'REQ%':       parseFloat(reqPctRow(r).toFixed(1)),
            'FILL%':      parseFloat(fillPctRow(r).toFixed(1)),
            REQ_REM:      reqRemRow(r),
            HOLD:         r.hold_qty  || 0,
            FNL_Q_REM:    fnlRow(r),
          }))
          data.push({
            '#': '', STORE: 'TOTAL',
            MBQ: tMbq, STORE_STK: tStk, REQ: tReq, ALLOC: tAlloc,
            'REQ%':  parseFloat(tReqPct.toFixed(1)),
            'FILL%': parseFloat(tFillPct.toFixed(1)),
            REQ_REM: Math.max(0, tReq - tAlloc), HOLD: tHold,
            FNL_Q_REM: Math.max(0, tStk + tAlloc - tHold),
          })
          const ws = XLSX.utils.json_to_sheet(data)
          const wb = XLSX.utils.book_new()
          const sn = `${storeDrillMajCat}${storeDrillRdc ? '_' + storeDrillRdc : ''}`.slice(0, 28)
          XLSX.utils.book_append_sheet(wb, ws, sn || 'StoreDrill')
          XLSX.writeFile(wb, `store_drill_${sn}_${todayIst()}.xlsx`)
        }

        const sdTh = (col, label, style = {}) => {
          const active = storeDrillSortCol === col
          return (
            <th onClick={() => { if (active) setStoreDrillSortDir(d => d === 'asc' ? 'desc' : 'asc'); else { setStoreDrillSortCol(col); setStoreDrillSortDir('desc') } }}
              style={{ cursor: 'pointer', userSelect: 'none', padding: '4px 8px', fontSize: 9, color: C.textMuted, fontWeight: 500, ...style }}>
              {label}{active ? (storeDrillSortDir === 'asc' ? ' ↑' : ' ↓') : ''}
            </th>
          )
        }

        const dash = <span style={{ color: '#d1d5db' }}>—</span>

        return (
          <div onClick={() => { setMajCatModalOpen(false); setDrill(null) }}
            style={{ position: 'fixed', inset: 0, background: 'rgba(15,23,42,0.45)', display: 'flex', alignItems: 'stretch', justifyContent: 'stretch', zIndex: 1000 }}>
            <div onClick={e => e.stopPropagation()}
              style={{ background: '#fff', width: '100vw', height: '100vh', display: 'flex', flexDirection: 'column' }}>
              <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', padding: '12px 16px', borderBottom: '1px solid #e2e8f0' }}>
                <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
                  <button onClick={popDrill} title="Back to MAJ_CATs"
                    style={{ display: 'flex', alignItems: 'center', gap: 4,
                             height: 28, padding: '0 10px', fontSize: 11, fontWeight: 600,
                             background: '#f1f5f9', color: C.text,
                             border: '1px solid #e2e8f0', borderRadius: 6,
                             cursor: 'pointer' }}>
                    ← Back
                  </button>
                  <div>
                    <div style={{ fontSize: 13, fontWeight: 700, color: C.text }}>
                      MAJ_CATs <span style={{ color: C.textMuted }}>›</span> Stores — {storeDrillMajCat}
                      {storeDrillRdc ? <span style={{ color: C.textSub, fontWeight: 500 }}> · RDC {storeDrillRdc}</span> : <span style={{ color: C.textSub, fontWeight: 500 }}> · all RDCs</span>}
                      {' '}({items.length})
                    </div>
                    <div style={{ fontSize: 10, color: C.textMuted, marginTop: 2 }}>
                      {storeDrillLoading
                        ? 'Loading…'
                        : <>
                            STK {tStk.toLocaleString()} · REQ {tReq.toLocaleString()} · ALLOC {tAlloc.toLocaleString()}
                            {tReq > 0 ? ` · REQ% ${tReqPct.toFixed(1)}%` : ''}
                            {tMbq > 0 ? ` · MBQ ${tMbq.toLocaleString()} · FILL% ${tFillPct.toFixed(1)}%` : ''}
                            {tHold > 0 ? ` · HOLD ${tHold.toLocaleString()}` : ''}
                            {' '}· Click any row for OPT-wise drill.
                          </>}
                    </div>
                  </div>
                </div>
                <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                  {canExport && (
                    <button onClick={exportDrill} disabled={!items.length}
                      style={{ display: 'flex', alignItems: 'center', gap: 4, height: 28, padding: '0 10px', fontSize: 11, fontWeight: 600, background: items.length ? '#16a34a' : '#94a3b8', color: '#fff', border: 'none', borderRadius: 6, cursor: items.length ? 'pointer' : 'not-allowed' }}>
                      <Download size={12}/> Excel
                    </button>
                  )}
                  <button onClick={() => { setMajCatModalOpen(false); setDrill(null) }}
                    title="Close all"
                    style={{ background: 'transparent', border: 'none', cursor: 'pointer', padding: 4, color: C.textSub }}>
                    <X size={16}/>
                  </button>
                </div>
              </div>
              <div style={{ overflow: 'auto', padding: '4px 0' }}>
                {storeDrillLoading ? (
                  <div style={{ padding: 32, textAlign: 'center', fontSize: 11, color: C.textMuted }}>Loading store-wise breakdown…</div>
                ) : items.length === 0 ? (
                  <div style={{ padding: 32, textAlign: 'center', fontSize: 11, color: C.textMuted }}>No stores received allocation for this MAJ_CAT{storeDrillRdc ? ` × ${storeDrillRdc}` : ''}.</div>
                ) : (
                  <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 11 }}>
                    <thead style={{ position: 'sticky', top: 0, background: '#f8fafc', borderBottom: '1px solid #e2e8f0', zIndex: 1 }}>
                      <tr>
                        <th style={{ padding: '4px 8px', textAlign: 'left', width: 32, fontSize: 9, color: C.textMuted }}>#</th>
                        {sdTh('werks',     'STORE',     { textAlign: 'left'  })}
                        {sdTh('mbq_qty',   'MBQ',       { textAlign: 'right' })}
                        {sdTh('store_stk', 'STORE_STK', { textAlign: 'right' })}
                        {sdTh('req_qty',   'REQ',       { textAlign: 'right' })}
                        {sdTh('alloc_qty', 'ALLOC',     { textAlign: 'right' })}
                        {sdTh('req_pct',   'REQ%',      { textAlign: 'right', width: 60 })}
                        {sdTh('fill_pct',  'FILL%',     { textAlign: 'right', width: 64 })}
                        {sdTh('req_rem',   'REQ_REM',   { textAlign: 'right' })}
                        {sdTh('hold_qty',  'HOLD',      { textAlign: 'right' })}
                        {sdTh('fnl_rem',   'FNL_Q_REM', { textAlign: 'right' })}
                      </tr>
                    </thead>
                    <tbody>
                      {items.map((r, i) => {
                        const rp = reqPctRow(r), fp = fillPctRow(r), rr = reqRemRow(r), fq = fnlRow(r)
                        // Drill down to OPT-wise for this store within the
                        // current (MAJ_CAT, RDC) context.
                        const onRowClick = () =>
                          openOptModal(storeDrillMajCat, storeDrillRdc, r.werks)
                        return (
                          <tr key={r.werks} onClick={onRowClick}
                              title="Click for OPT-wise breakdown at this store"
                              style={{ borderTop: '1px solid #f1f5f9', cursor: 'pointer' }}>
                            <td style={{ padding: '5px 8px', color: C.textMuted, fontVariantNumeric: 'tabular-nums' }}>{i + 1}</td>
                            <td style={{ padding: '5px 8px', fontWeight: 600, color: C.primary, textDecoration: 'underline dotted' }}>{r.werks}</td>
                            <td style={{ padding: '5px 8px', textAlign: 'right', color: C.textSub, fontVariantNumeric: 'tabular-nums' }}>{(r.mbq_qty   || 0) > 0 ? r.mbq_qty.toLocaleString()   : dash}</td>
                            <td style={{ padding: '5px 8px', textAlign: 'right', color: C.textSub, fontVariantNumeric: 'tabular-nums' }}>{(r.store_stk || 0) > 0 ? r.store_stk.toLocaleString() : dash}</td>
                            <td style={{ padding: '5px 8px', textAlign: 'right', color: C.textSub, fontVariantNumeric: 'tabular-nums' }}>{(r.req_qty   || 0) > 0 ? r.req_qty.toLocaleString()   : dash}</td>
                            <td style={{ padding: '5px 8px', textAlign: 'right', fontVariantNumeric: 'tabular-nums', fontWeight: 600 }}>{(r.alloc_qty || 0) > 0 ? r.alloc_qty.toLocaleString() : dash}</td>
                            <td style={{ padding: '5px 8px', textAlign: 'right', fontVariantNumeric: 'tabular-nums', fontSize: 10, color: rp >= 90 ? '#10b981' : rp >= 60 ? '#f59e0b' : C.textMuted }}>{(r.req_qty || 0) > 0 ? `${rp.toFixed(0)}%` : dash}</td>
                            <td style={{ padding: '5px 8px', textAlign: 'right', fontVariantNumeric: 'tabular-nums', fontSize: 10, color: fp >= 100 ? '#10b981' : fp >= 70 ? '#f59e0b' : C.textMuted }}>{(r.mbq_qty || 0) > 0 ? `${fp.toFixed(0)}%` : dash}</td>
                            <td style={{ padding: '5px 8px', textAlign: 'right', color: C.textSub, fontVariantNumeric: 'tabular-nums' }}>{rr > 0 ? rr.toLocaleString() : dash}</td>
                            <td style={{ padding: '5px 8px', textAlign: 'right', color: C.textSub, fontVariantNumeric: 'tabular-nums' }}>{(r.hold_qty || 0) > 0 ? r.hold_qty.toLocaleString() : dash}</td>
                            <td style={{ padding: '5px 8px', textAlign: 'right', color: C.textSub, fontVariantNumeric: 'tabular-nums' }}>{fq > 0 ? fq.toLocaleString() : dash}</td>
                          </tr>
                        )
                      })}
                      <tr style={{ borderTop: '2px solid #cbd5e1', background: '#f8fafc', fontWeight: 700 }}>
                        <td/>
                        <td style={{ padding: '6px 8px', color: C.text }}>TOTAL</td>
                        <td style={{ padding: '6px 8px', textAlign: 'right', fontVariantNumeric: 'tabular-nums' }}>{tMbq.toLocaleString()}</td>
                        <td style={{ padding: '6px 8px', textAlign: 'right', fontVariantNumeric: 'tabular-nums' }}>{tStk.toLocaleString()}</td>
                        <td style={{ padding: '6px 8px', textAlign: 'right', fontVariantNumeric: 'tabular-nums' }}>{tReq.toLocaleString()}</td>
                        <td style={{ padding: '6px 8px', textAlign: 'right', fontVariantNumeric: 'tabular-nums' }}>{tAlloc.toLocaleString()}</td>
                        <td style={{ padding: '6px 8px', textAlign: 'right', fontVariantNumeric: 'tabular-nums', fontSize: 10, color: tReqPct >= 90 ? '#10b981' : tReqPct >= 60 ? '#f59e0b' : C.textMuted }}>{tReq > 0 ? `${tReqPct.toFixed(0)}%` : '—'}</td>
                        <td style={{ padding: '6px 8px', textAlign: 'right', fontVariantNumeric: 'tabular-nums', fontSize: 10, color: tFillPct >= 100 ? '#10b981' : tFillPct >= 70 ? '#f59e0b' : C.textMuted }}>{tMbq > 0 ? `${tFillPct.toFixed(0)}%` : '—'}</td>
                        <td style={{ padding: '6px 8px', textAlign: 'right', fontVariantNumeric: 'tabular-nums' }}>{Math.max(0, tReq - tAlloc).toLocaleString()}</td>
                        <td style={{ padding: '6px 8px', textAlign: 'right', fontVariantNumeric: 'tabular-nums' }}>{tHold.toLocaleString()}</td>
                        <td style={{ padding: '6px 8px', textAlign: 'right', fontVariantNumeric: 'tabular-nums' }}>{Math.max(0, tStk + tAlloc - tHold).toLocaleString()}</td>
                      </tr>
                    </tbody>
                  </table>
                )}
              </div>
            </div>
          </div>
        )
      })()}

      {/* ═══════════ Per-cell calc popover (Phase 1B) ═══════════
          Anchored near the clicked cell. metric determines which formula
          + values to render. STORE_STK additionally lazy-loads the SLOC
          inventory breakdown via /listing/sloc-breakdown. */}
      {calcPopover && (() => {
        const { metric, mc, rdc, cell, anchor, sloc, slocLoading, stkTtl } = calcPopover
        const reqPctV  = (cell.req_qty || 0) > 0 ? (cell.alloc_qty || 0) / cell.req_qty * 100 : 0
        const fillPctV = (cell.mbq_qty || 0) > 0 ? ((cell.store_stk || 0) + (cell.alloc_qty || 0)) / cell.mbq_qty * 100 : 0
        const msaRem   = Math.max(0, (cell.stock_avail || 0) - (cell.alloc_qty || 0) - (cell.hold_qty || 0))
        const reqRemV  = Math.max(0, (cell.req_qty || 0) - (cell.alloc_qty || 0))
        const convPct  = (cell.req_qty || 0) > 0 ? (cell.alloc_qty || 0) / cell.req_qty * 100 : 0

        // Position: prefer right-below the cell; clamp to viewport.
        const W = 360, H = 280
        const vw = typeof window !== 'undefined' ? window.innerWidth : 1280
        const vh = typeof window !== 'undefined' ? window.innerHeight : 800
        let x = (anchor?.x || 0) - W   // align right edge with cell right
        let y = (anchor?.y || 0) + 4
        if (x < 8) x = 8
        if (x + W > vw - 8) x = vw - W - 8
        if (y + H > vh - 8) y = (anchor?.y || 0) - H - 6
        if (y < 8) y = 8

        const Row = ({ label, val, accent }) => (
          <div style={{ display: 'flex', justifyContent: 'space-between',
                        padding: '3px 0', fontSize: 11, color: C.text }}>
            <span style={{ color: C.textSub }}>{label}</span>
            <span style={{ fontWeight: 600, color: accent || C.text,
                           fontVariantNumeric: 'tabular-nums' }}>{val}</span>
          </div>
        )
        const fmt = (n, d=0) =>
          (n === null || n === undefined || isNaN(n)) ? '—'
          : d === 0 ? Math.round(n).toLocaleString()
          : Number(n).toLocaleString(undefined, { maximumFractionDigits: d })

        const titles = {
          MBQ:       'MBQ — Minimum Buying Quantity',
          STOCK:     'STOCK — MSA Pool Stock',
          STORE_STK: 'STORE_STK — Store on-hand stock',
          EXCESS:    'EXCESS_STK — Surplus over 2× MBQ',
          REQ:       'REQ — Requirement',
          ALLOC:     'ALLOC — Allocation summary',
          REQ_REM:   'REQ_REM — Remaining requirement',
          MSA_REM:   'MSA_REM — Remaining MSA pool',
        }

        let body
        if (metric === 'MBQ') {
          body = (<>
            <div style={{ fontSize: 10, color: C.textMuted, marginBottom: 6 }}>
              OPT_MBQ = round(ACS_D + rate × ALC_D, 0).<br/>
              rate = max(L-7 daily sale, AUTO_GEN_ART_SALE) when established;<br/>
              max(PER_OPT_SALE, L-7, AUTO_GEN_ART_SALE) when AGE &lt; threshold.
            </div>
            <Row label="MBQ (aggregate)" val={fmt(cell.mbq_qty)} accent={C.primary}/>
            <Row label="STORE_STK"       val={fmt(cell.store_stk)}/>
            <Row label="REQ = max(0, MBQ − STORE_STK)" val={fmt(cell.req_qty)}/>
          </>)
        } else if (metric === 'STOCK') {
          body = (<>
            <div style={{ fontSize: 10, color: C.textMuted, marginBottom: 6 }}>
              MSA pool size for this RDC. Σ FNL_Q across (GEN_ART × CLR × VAR_ART × SZ).
              This is the supply pool stage C draws from.
            </div>
            <Row label="STOCK"        val={fmt(cell.stock_avail)} accent={C.primary}/>
            <Row label="ALLOC"        val={fmt(cell.alloc_qty)}/>
            <Row label="HOLD"         val={fmt(cell.hold_qty)}/>
            <Row label="MSA_REM = STOCK − ALLOC − HOLD" val={fmt(msaRem)}/>
            <Row label="STK% = ALLOC / STOCK"
                 val={cell.stock_avail > 0 ? `${(cell.alloc_qty/cell.stock_avail*100).toFixed(1)}%` : '—'}/>
          </>)
        } else if (metric === 'STORE_STK') {
          body = (<>
            <div style={{ fontSize: 10, color: C.textMuted, marginBottom: 6 }}>
              Σ MJ_STK_TTL across stores. Breakdown by SLOC below — every
              SLOC column on ARS_LISTING is summed for this (MAJ_CAT{rdc ? `, ${rdc}` : ''}).
            </div>
            <Row label="STORE_STK (aggregate)" val={fmt(cell.store_stk)} accent={C.primary}/>
            <div style={{ borderTop: '1px solid #f1f5f9', marginTop: 6, paddingTop: 6,
                          maxHeight: 180, overflow: 'auto' }}>
              {slocLoading
                ? <div style={{ fontSize: 10, color: C.textMuted, padding: 4 }}>Loading SLOCs…</div>
                : (!sloc || sloc.length === 0)
                  ? <div style={{ fontSize: 10, color: C.textMuted, padding: 4 }}>No SLOC inventory.</div>
                  : (
                    <>
                      {sloc.map(s => (
                        <Row key={s.sloc} label={s.sloc} val={fmt(s.qty)}/>
                      ))}
                      {stkTtl !== undefined && (
                        <div style={{ borderTop: '1px dashed #e2e8f0', marginTop: 4, paddingTop: 4 }}>
                          <Row label="STK_TTL (Σ all SLOC)" val={fmt(stkTtl)} accent={C.primary}/>
                        </div>
                      )}
                    </>
                  )
              }
            </div>
          </>)
        } else if (metric === 'EXCESS') {
          body = (<>
            <div style={{ fontSize: 10, color: C.textMuted, marginBottom: 6 }}>
              EXCESS_STK = max(0, STK_TTL − excess_multiplier × OPT_MBQ).<br/>
              Computed per-OPT in ARS_LISTING (Part 4d). MIX rows skipped.<br/>
              Default excess_multiplier = 2× (rows with stock above 2× their
              target are flagged excess and don't add to grid REQ).
            </div>
            <Row label="EXCESS_STK"  val={fmt(cell.excess_stk)} accent="#ea580c"/>
            <Row label="STORE_STK"   val={fmt(cell.store_stk)}/>
            <Row label="MBQ"         val={fmt(cell.mbq_qty)}/>
          </>)
        } else if (metric === 'REQ') {
          body = (<>
            <div style={{ fontSize: 10, color: C.textMuted, marginBottom: 6 }}>
              REQ = max(0, MBQ − STORE_STK). Drives Stage C waterfall demand.
            </div>
            <Row label="MBQ"        val={fmt(cell.mbq_qty)}/>
            <Row label="STORE_STK"  val={fmt(cell.store_stk)}/>
            <Row label="REQ"        val={fmt(cell.req_qty)} accent={C.primary}/>
            <Row label="ALLOC"      val={fmt(cell.alloc_qty)}/>
            <Row label="REQ_REM"    val={fmt(reqRemV)}/>
          </>)
        } else if (metric === 'ALLOC') {
          body = (<>
            <div style={{ fontSize: 10, color: C.textMuted, marginBottom: 6 }}>
              ALLOC = Σ SHIP_QTY from Stage C; HOLD = warehouse buffer.<br/>
              REQ% = ALLOC / REQ. FILL% = (STORE_STK + ALLOC) / MBQ.
            </div>
            <Row label="MBQ"         val={fmt(cell.mbq_qty)}/>
            <Row label="REQ"         val={fmt(cell.req_qty)}/>
            <Row label="REQ_REM"     val={fmt(reqRemV)}/>
            <Row label="ALLOC"       val={fmt(cell.alloc_qty)} accent={C.primary}/>
            <Row label="HOLD"        val={fmt(cell.hold_qty)}/>
            <Row label="REQ%"        val={cell.req_qty > 0 ? `${reqPctV.toFixed(1)}%` : '—'}
                 accent={reqPctV >= 90 ? '#10b981' : reqPctV >= 60 ? '#f59e0b' : C.text}/>
            <Row label="FILL%"       val={cell.mbq_qty > 0 ? `${fillPctV.toFixed(1)}%` : '—'}
                 accent={fillPctV >= 100 ? '#10b981' : fillPctV >= 70 ? '#f59e0b' : C.text}/>
          </>)
        } else if (metric === 'REQ_REM') {
          body = (<>
            <div style={{ fontSize: 10, color: C.textMuted, marginBottom: 6 }}>
              REQ_REM = max(0, REQ − ALLOC). What's left unfilled.<br/>
              Conversion = ALLOC / REQ.
            </div>
            <Row label="MBQ"          val={fmt(cell.mbq_qty)}/>
            <Row label="REQ"          val={fmt(cell.req_qty)}/>
            <Row label="ALLOC"        val={fmt(cell.alloc_qty)}/>
            <Row label="REQ_REM"      val={fmt(reqRemV)} accent={C.primary}/>
            <Row label="Conversion %" val={cell.req_qty > 0 ? `${convPct.toFixed(1)}%` : '—'}
                 accent={convPct >= 90 ? '#10b981' : convPct >= 60 ? '#f59e0b' : C.text}/>
          </>)
        } else if (metric === 'MSA_REM') {
          body = (<>
            <div style={{ fontSize: 10, color: C.textMuted, marginBottom: 6 }}>
              MSA_REM = max(0, STOCK − ALLOC − HOLD). What's left in the MSA
              pool at this RDC after the run. Was called FNL_Q_REM.
            </div>
            <Row label="STOCK (Int. WH)" val={fmt(cell.stock_avail)}/>
            <Row label="REQ"             val={fmt(cell.req_qty)}/>
            <Row label="ALLOC"           val={fmt(cell.alloc_qty)}/>
            <Row label="HOLD"            val={fmt(cell.hold_qty)}/>
            <Row label="MSA_REM"         val={fmt(msaRem)} accent={C.primary}/>
          </>)
        } else {
          body = <div style={{ fontSize: 11, color: C.textMuted }}>No details.</div>
        }

        return (
          <>
            <div onClick={() => setCalcPopover(null)}
                 style={{ position: 'fixed', inset: 0, background: 'transparent', zIndex: 1100 }}/>
            <div onClick={e => e.stopPropagation()}
                 style={{ position: 'fixed', left: x, top: y, width: W,
                          background: '#fff', border: '1px solid #e2e8f0',
                          borderRadius: 8, boxShadow: '0 10px 25px rgba(15,23,42,0.18)',
                          zIndex: 1101, padding: 12 }}>
              <div style={{ display: 'flex', justifyContent: 'space-between',
                            alignItems: 'center', marginBottom: 6 }}>
                <div style={{ fontSize: 12, fontWeight: 700, color: C.text }}>
                  {titles[metric] || metric}
                </div>
                <button onClick={() => setCalcPopover(null)}
                        style={{ background: 'none', border: 'none', cursor: 'pointer',
                                 padding: 2, color: C.textSub }}><X size={12}/></button>
              </div>
              <div style={{ fontSize: 10, color: C.textMuted, marginBottom: 8 }}>
                {mc}{rdc ? ` · ${rdc}` : ' · TOTAL'}
              </div>
              {body}
            </div>
          </>
        )
      })()}

      {/* ═══════════ OPT-wise drill modal (Phase 2) ═══════════
          Opens when the user clicks a MAJ_CAT name or aggregate row.
          Shows one row per (WERKS, GEN_ART_NUMBER, CLR) with OPT-grain
          MBQ/REQ/ALLOC/HOLD/MSA_REM + ALLOC_REMARKS audit trail.
          Click a row → opens VAR-art modal. */}
      {majCatModalOpen && drill?.view === 'opt' && (() => {
        const rows = [...(optModalData || [])]
        // Sort
        rows.sort((a, b) => {
          const av = a[optModalSortCol]
          const bv = b[optModalSortCol]
          const an = (av === null || av === undefined) ? -Infinity : av
          const bn = (bv === null || bv === undefined) ? -Infinity : bv
          if (typeof an === 'string' || typeof bn === 'string') {
            return optModalSortDir === 'asc'
              ? String(an).localeCompare(String(bn))
              : String(bn).localeCompare(String(an))
          }
          return optModalSortDir === 'asc' ? an - bn : bn - an
        })
        const tShip  = rows.reduce((s, r) => s + (r.ALLOC_QTY || 0), 0)
        const tHold  = rows.reduce((s, r) => s + (r.HOLD_QTY  || 0), 0)
        const tReq   = rows.reduce((s, r) => s + (r.OPT_REQ   || 0), 0)
        const tMbq   = rows.reduce((s, r) => s + (r.OPT_MBQ   || 0), 0)
        const tStk   = rows.reduce((s, r) => s + (r.STK_TTL   || 0), 0)
        const tEx    = rows.reduce((s, r) => s + (r.EXCESS_STK|| 0), 0)
        const tMsa   = rows.reduce((s, r) => s + (r.MSA_FNL_Q_REM || 0), 0)

        const th = (col, label, extraStyle={}) => (
          <th onClick={() => {
                if (optModalSortCol === col)
                  setOptModalSortDir(d => d === 'asc' ? 'desc' : 'asc')
                else { setOptModalSortCol(col); setOptModalSortDir('desc') }
              }}
              style={{ cursor: 'pointer', userSelect: 'none', padding: '4px 8px',
                       textAlign: 'right', fontSize: 9, color: C.textMuted,
                       fontWeight: 600, ...extraStyle }}>
            {label}{optModalSortCol === col ? (optModalSortDir === 'asc' ? ' ↑' : ' ↓') : ''}
          </th>
        )
        const dash = <span style={{ color: '#d1d5db' }}>—</span>
        const fmt0 = v => (v === null || v === undefined || v === 0) ? dash : Math.round(v).toLocaleString()

        return (
          <div onClick={() => { setMajCatModalOpen(false); setDrill(null) }}
            style={{ position: 'fixed', inset: 0, background: 'rgba(15,23,42,0.45)',
                     display: 'flex', alignItems: 'stretch', justifyContent: 'stretch',
                     zIndex: 1000 }}>
            <div onClick={e => e.stopPropagation()}
              style={{ background: '#fff', width: '100vw', height: '100vh',
                       display: 'flex', flexDirection: 'column' }}>
              <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between',
                            padding: '12px 16px', borderBottom: '1px solid #e2e8f0' }}>
                <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
                  <button onClick={popDrill} title="Back to Stores"
                    style={{ display: 'flex', alignItems: 'center', gap: 4,
                             height: 28, padding: '0 10px', fontSize: 11, fontWeight: 600,
                             background: '#f1f5f9', color: C.text,
                             border: '1px solid #e2e8f0', borderRadius: 6,
                             cursor: 'pointer' }}>
                    ← Back
                  </button>
                  <div>
                    <div style={{ fontSize: 13, fontWeight: 700, color: C.text }}>
                      MAJ_CATs <span style={{ color: C.textMuted }}>›</span> Stores <span style={{ color: C.textMuted }}>›</span> OPTs — {optModalMajCat}
                      {optModalRdc   ? ` · ${optModalRdc}`     : ' · ALL RDCs'}
                      {optModalWerks ? ` · STORE ${optModalWerks}` : ''}
                      {!optModalLoading && ` (${rows.length} OPTs)`}
                    </div>
                    <div style={{ fontSize: 10, color: C.textMuted, marginTop: 2 }}>
                      MBQ {Math.round(tMbq).toLocaleString()} · STK_TTL {Math.round(tStk).toLocaleString()}
                      {tEx > 0  ? ` · EXCESS ${Math.round(tEx).toLocaleString()}`  : ''}
                      {' '}· REQ {Math.round(tReq).toLocaleString()} · ALLOC {Math.round(tShip).toLocaleString()}
                      {tHold > 0 ? ` · HOLD ${Math.round(tHold).toLocaleString()}` : ''}
                      {' '}· MSA_REM {Math.round(tMsa).toLocaleString()}
                      {' '}· Click any row for VAR_ART × SZ drill.
                    </div>
                  </div>
                </div>
                <button onClick={() => { setMajCatModalOpen(false); setDrill(null) }}
                  title="Close all"
                  style={{ background: 'transparent', border: 'none', cursor: 'pointer',
                           padding: 4, color: C.textSub }}><X size={16}/></button>
              </div>
              <div style={{ overflow: 'auto', padding: '4px 0' }}>
                {optModalLoading
                  ? <div style={{ padding: 24, textAlign: 'center', fontSize: 11, color: C.textMuted }}>Loading…</div>
                  : rows.length === 0
                    ? <div style={{ padding: 24, textAlign: 'center', fontSize: 11, color: C.textMuted }}>No OPTs for this filter.</div>
                    : (
                  <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 11 }}>
                    <thead style={{ position: 'sticky', top: 0, zIndex: 1, background: '#f8fafc' }}>
                      <tr style={{ borderBottom: '1px solid #e2e8f0' }}>
                        <th style={{ padding: '4px 8px', textAlign: 'left',  fontSize: 9, color: C.textMuted, fontWeight: 600 }}>#</th>
                        {th('WERKS',             'WERKS',     { textAlign: 'left' })}
                        {th('GEN_ART_NUMBER',    'GEN_ART',   { textAlign: 'left' })}
                        {th('CLR',               'CLR',       { textAlign: 'left' })}
                        {th('OPT_TYPE',          'OPT',       { textAlign: 'left' })}
                        {th('OPT_PRIORITY_RANK', 'RANK')}
                        {th('ACS_D',             'ACS_D')}
                        {th('OPT_MBQ',           'MBQ')}
                        {th('STK_TTL',           'STK_TTL')}
                        {th('EXCESS_STK',        'EXCESS')}
                        {th('OPT_REQ',           'REQ')}
                        {th('ALLOC_QTY',         'ALLOC')}
                        {th('HOLD_QTY',          'HOLD')}
                        {th('MSA_FNL_Q_REM',     'MSA_REM')}
                        {th('ALLOC_STATUS',      'STATUS',    { textAlign: 'left' })}
                        {th('ALLOC_RESULT',      'RESULT',    { textAlign: 'left' })}
                        {th('ALLOC_WHY',         'WHY',       { textAlign: 'left' })}
                        {th('ALLOC_NOTE',        'NOTE (hover: step by step)', { textAlign: 'left' })}
                      </tr>
                    </thead>
                    <tbody>
                      {rows.map((r, i) => {
                        const onRowClick = () => openVarDrill(
                          optModalMajCat, r.WERKS, r.GEN_ART_NUMBER, r.CLR || '',
                          optModalRdc || null, { ...r }
                        )
                        const reqV  = r.OPT_REQ   || 0
                        const reqRm = Math.max(0, reqV - (r.ALLOC_QTY || 0))
                        const statusColor =
                          r.ALLOC_STATUS === 'ALLOCATED' ? '#10b981'
                          : r.ALLOC_STATUS === 'PARTIAL'   ? '#f59e0b'
                          : r.ALLOC_STATUS === 'SKIPPED'   ? '#ef4444'
                          : C.textSub
                        return (
                          <tr key={i} onClick={onRowClick}
                              title="Click for VAR_ART × SZ drill"
                              style={{ borderTop: '1px solid #f1f5f9', cursor: 'pointer' }}>
                            <td style={{ padding: '5px 8px', color: C.textMuted, fontVariantNumeric: 'tabular-nums' }}>{i+1}</td>
                            <td style={{ padding: '5px 8px', color: C.text, fontWeight: 600 }}>{r.WERKS}</td>
                            <td style={{ padding: '5px 8px', color: C.textSub, fontVariantNumeric: 'tabular-nums' }}>{r.GEN_ART_NUMBER}</td>
                            <td style={{ padding: '5px 8px', color: C.textSub }}>{r.CLR || dash}{r.OPT_TYPE === 'MIX' && r.RNG_SEG ? <span title="MIX line of this range segment (MIX-LINE AGGREGATION: MAJ + RNG)" style={{ color: C.textMuted }}> · {r.RNG_SEG}</span> : null}</td>
                            <td style={{ padding: '5px 8px', color: C.text }}>{r.OPT_TYPE || dash}</td>
                            <td style={{ padding: '5px 8px', textAlign: 'right', color: C.textSub, fontVariantNumeric: 'tabular-nums' }}>{fmt0(r.OPT_PRIORITY_RANK)}</td>
                            <td style={{ padding: '5px 8px', textAlign: 'right', color: C.textSub, fontVariantNumeric: 'tabular-nums' }}>{fmt0(r.ACS_D)}</td>
                            <td style={{ padding: '5px 8px', textAlign: 'right', color: C.textSub, fontVariantNumeric: 'tabular-nums' }}>{fmt0(r.OPT_MBQ)}</td>
                            <td style={{ padding: '5px 8px', textAlign: 'right', color: C.textSub, fontVariantNumeric: 'tabular-nums' }}>{fmt0(r.STK_TTL)}</td>
                            <td style={{ padding: '5px 8px', textAlign: 'right', color: (r.EXCESS_STK || 0) > 0 ? '#ea580c' : C.textSub, fontVariantNumeric: 'tabular-nums' }}>{fmt0(r.EXCESS_STK)}</td>
                            <td style={{ padding: '5px 8px', textAlign: 'right', color: C.textSub, fontVariantNumeric: 'tabular-nums' }}>{fmt0(r.OPT_REQ)}</td>
                            <td style={{ padding: '5px 8px', textAlign: 'right', fontWeight: 600, fontVariantNumeric: 'tabular-nums' }}>{fmt0(r.ALLOC_QTY)}</td>
                            <td style={{ padding: '5px 8px', textAlign: 'right', color: C.textSub, fontVariantNumeric: 'tabular-nums' }}>{fmt0(r.HOLD_QTY)}</td>
                            <td style={{ padding: '5px 8px', textAlign: 'right', color: C.textSub, fontVariantNumeric: 'tabular-nums' }}>{fmt0(r.MSA_FNL_Q_REM)}</td>
                            <td style={{ padding: '5px 8px', color: statusColor, fontWeight: 600, fontSize: 10 }}>{r.ALLOC_STATUS || dash}</td>
                            <td style={{ padding: '5px 8px' }}><AllocResultChip row={r} /></td>
                            <td style={{ padding: '5px 8px', color: C.textSub, fontSize: 10, whiteSpace: 'nowrap' }}>{r.ALLOC_WHY || dash}</td>
                            <td style={{ padding: '5px 8px', color: C.text, fontSize: 10 }}><AllocNoteCell row={r} /></td>
                          </tr>
                        )
                      })}
                    </tbody>
                  </table>
                )}
              </div>
            </div>
          </div>
        )
      })()}

      {/* ═══════════ VAR_ART × SZ drill modal (Phase 2) ═══════════ */}
      {majCatModalOpen && drill?.view === 'var' && (() => {
        const ctx  = varModalCtx || {}
        const rows = [...(varModalData || [])]
        rows.sort((a, b) => {
          const av = a[varModalSortCol]
          const bv = b[varModalSortCol]
          const an = (av === null || av === undefined) ? -Infinity : av
          const bn = (bv === null || bv === undefined) ? -Infinity : bv
          if (typeof an === 'string' || typeof bn === 'string') {
            return varModalSortDir === 'asc'
              ? String(an).localeCompare(String(bn))
              : String(bn).localeCompare(String(an))
          }
          return varModalSortDir === 'asc' ? an - bn : bn - an
        })

        const th = (col, label, extraStyle={}) => (
          <th onClick={() => {
                if (varModalSortCol === col)
                  setVarModalSortDir(d => d === 'asc' ? 'desc' : 'asc')
                else { setVarModalSortCol(col); setVarModalSortDir('desc') }
              }}
              style={{ cursor: 'pointer', userSelect: 'none', padding: '4px 8px',
                       textAlign: 'right', fontSize: 9, color: C.textMuted,
                       fontWeight: 600, ...extraStyle }}>
            {label}{varModalSortCol === col ? (varModalSortDir === 'asc' ? ' ↑' : ' ↓') : ''}
          </th>
        )
        const dash = <span style={{ color: '#d1d5db' }}>—</span>
        const fmt0 = v => (v === null || v === undefined || v === 0) ? dash : Math.round(v).toLocaleString()

        const tShip = rows.reduce((s, r) => s + (r.ALLOC_QTY || r.SHIP_QTY || 0), 0)
        const tHold = rows.reduce((s, r) => s + (r.HOLD_QTY  || 0), 0)
        const tMbq  = rows.reduce((s, r) => s + (r.SZ_MBQ    || 0), 0)
        const tReq  = rows.reduce((s, r) => s + (r.SZ_REQ    || 0), 0)
        const tStk  = rows.reduce((s, r) => s + (r.SZ_STK    || 0), 0)
        const tFnl  = rows.reduce((s, r) => s + (r.FNL_Q     || 0), 0)
        const tRem  = rows.reduce((s, r) => s + (r.FNL_Q_REM || 0), 0)

        return (
          <div onClick={() => { setMajCatModalOpen(false); setDrill(null) }}
            style={{ position: 'fixed', inset: 0, background: 'rgba(15,23,42,0.45)',
                     display: 'flex', alignItems: 'stretch', justifyContent: 'stretch',
                     zIndex: 1000 }}>
            <div onClick={e => e.stopPropagation()}
              style={{ background: '#fff', width: '100vw', height: '100vh',
                       display: 'flex', flexDirection: 'column' }}>
              <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between',
                            padding: '12px 16px', borderBottom: '1px solid #e2e8f0' }}>
                <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
                  <button onClick={popDrill} title="Back to OPTs"
                    style={{ display: 'flex', alignItems: 'center', gap: 4,
                             height: 28, padding: '0 10px', fontSize: 11, fontWeight: 600,
                             background: '#f1f5f9', color: C.text,
                             border: '1px solid #e2e8f0', borderRadius: 6,
                             cursor: 'pointer' }}>
                    ← Back
                  </button>
                  <div>
                    <div style={{ fontSize: 13, fontWeight: 700, color: C.text }}>
                      MAJ_CATs <span style={{ color: C.textMuted }}>›</span> Stores <span style={{ color: C.textMuted }}>›</span> OPTs <span style={{ color: C.textMuted }}>›</span> VAR_ART × SZ — {ctx.werks} · {ctx.gen_art}
                      {ctx.clr ? ` · ${ctx.clr}` : ''}
                      {ctx.rdc ? ` · ${ctx.rdc}` : ''}
                      {!varModalLoading && ` (${rows.length} rows)`}
                    </div>
                    <div style={{ fontSize: 10, color: C.textMuted, marginTop: 2 }}>
                      MBQ {Math.round(tMbq).toLocaleString()} · STK {Math.round(tStk).toLocaleString()}
                      {' '}· REQ {Math.round(tReq).toLocaleString()} · ALLOC {Math.round(tShip).toLocaleString()}
                      {tHold > 0 ? ` · HOLD ${Math.round(tHold).toLocaleString()}` : ''}
                      {' '}· FNL_Q {Math.round(tFnl).toLocaleString()} · MSA_REM {Math.round(tRem).toLocaleString()}
                    </div>
                  </div>
                </div>
                <button onClick={() => { setMajCatModalOpen(false); setDrill(null) }}
                  title="Close all"
                  style={{ background: 'transparent', border: 'none', cursor: 'pointer',
                           padding: 4, color: C.textSub }}><X size={16}/></button>
              </div>
              <div style={{ overflow: 'auto', padding: '4px 0' }}>
                {varModalLoading
                  ? <div style={{ padding: 24, textAlign: 'center', fontSize: 11, color: C.textMuted }}>Loading…</div>
                  : rows.length === 0
                    ? <div style={{ padding: 24, textAlign: 'center', fontSize: 11, color: C.textMuted }}>No allocation rows.</div>
                    : (
                  <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 11 }}>
                    <thead style={{ position: 'sticky', top: 0, zIndex: 1, background: '#f8fafc' }}>
                      <tr style={{ borderBottom: '1px solid #e2e8f0' }}>
                        <th style={{ padding: '4px 8px', textAlign: 'left', fontSize: 9, color: C.textMuted, fontWeight: 600 }}>#</th>
                        {th('VAR_ART',     'VAR_ART', { textAlign: 'left' })}
                        {th('SZ',          'SZ',      { textAlign: 'left' })}
                        {th('CONT',        'CONT')}
                        {th('PAK_SZ',      'PAK_SZ')}
                        {th('SZ_MBQ',      'SZ_MBQ')}
                        {th('SZ_STK',      'SZ_STK')}
                        {th('SZ_REQ',      'SZ_REQ')}
                        {th('FNL_Q',       'FNL_Q')}
                        {th('FNL_Q_REM',   'MSA_REM')}
                        {th('SHIP_QTY',    'SHIP')}
                        {th('FROM_HOLD_QTY','from_HOLD')}
                        {th('HOLD_QTY',    'HOLD')}
                        {th('ALLOC_QTY',   'ALLOC')}
                        {th('ALLOC_STATUS','STATUS',  { textAlign: 'left' })}
                        {th('SKIP_REASON', 'REASON',  { textAlign: 'left' })}
                        {th('ALLOC_RESULT','RESULT',  { textAlign: 'left' })}
                        {th('ALLOC_NOTE',  'NOTE (hover: step by step)', { textAlign: 'left' })}
                        <th style={{ padding: '4px 8px', textAlign: 'left', fontSize: 9, color: C.textMuted, fontWeight: 600 }}>BAND TRACE</th>
                      </tr>
                    </thead>
                    <tbody>
                      {rows.map((r, i) => {
                        const statusColor =
                          r.ALLOC_STATUS === 'ALLOCATED' ? '#10b981'
                          : r.ALLOC_STATUS === 'PARTIAL'   ? '#f59e0b'
                          : r.ALLOC_STATUS === 'SKIPPED'   ? '#ef4444'
                          : C.textSub
                        return (
                          <tr key={i} style={{ borderTop: '1px solid #f1f5f9' }}>
                            <td style={{ padding: '5px 8px', color: C.textMuted, fontVariantNumeric: 'tabular-nums' }}>{i+1}</td>
                            <td style={{ padding: '5px 8px', color: C.text, fontVariantNumeric: 'tabular-nums' }}>{r.VAR_ART}</td>
                            <td style={{ padding: '5px 8px', color: C.text, fontWeight: 600 }}>{r.SZ}</td>
                            <td style={{ padding: '5px 8px', textAlign: 'right', color: C.textSub, fontVariantNumeric: 'tabular-nums' }}>
                              {r.CONT != null ? Number(r.CONT).toFixed(3) : dash}
                            </td>
                            <td style={{ padding: '5px 8px', textAlign: 'right', color: C.textSub, fontVariantNumeric: 'tabular-nums' }}>{fmt0(r.PAK_SZ)}</td>
                            <td style={{ padding: '5px 8px', textAlign: 'right', color: C.textSub, fontVariantNumeric: 'tabular-nums' }}>{fmt0(r.SZ_MBQ)}</td>
                            <td style={{ padding: '5px 8px', textAlign: 'right', color: C.textSub, fontVariantNumeric: 'tabular-nums' }}>{fmt0(r.SZ_STK)}</td>
                            <td style={{ padding: '5px 8px', textAlign: 'right', color: C.textSub, fontVariantNumeric: 'tabular-nums' }}>{fmt0(r.SZ_REQ)}</td>
                            <td style={{ padding: '5px 8px', textAlign: 'right', color: C.textSub, fontVariantNumeric: 'tabular-nums' }}>{fmt0(r.FNL_Q)}</td>
                            <td style={{ padding: '5px 8px', textAlign: 'right', color: C.textSub, fontVariantNumeric: 'tabular-nums' }}>{fmt0(r.FNL_Q_REM)}</td>
                            <td style={{ padding: '5px 8px', textAlign: 'right', fontVariantNumeric: 'tabular-nums' }}>{fmt0(r.SHIP_QTY)}</td>
                            <td style={{ padding: '5px 8px', textAlign: 'right', color: '#a16207', fontVariantNumeric: 'tabular-nums' }}>{fmt0(r.FROM_HOLD_QTY)}</td>
                            <td style={{ padding: '5px 8px', textAlign: 'right', color: '#b45309', fontVariantNumeric: 'tabular-nums' }}>{fmt0(r.HOLD_QTY)}</td>
                            <td style={{ padding: '5px 8px', textAlign: 'right', fontWeight: 600, fontVariantNumeric: 'tabular-nums' }}>{fmt0(r.ALLOC_QTY)}</td>
                            <td style={{ padding: '5px 8px', color: statusColor, fontWeight: 600, fontSize: 10 }}>{r.ALLOC_STATUS || dash}</td>
                            <td style={{ padding: '5px 8px', color: C.textSub, fontSize: 10 }}>{r.SKIP_REASON || dash}</td>
                            <td style={{ padding: '5px 8px' }}><AllocResultChip row={r} /></td>
                            <td style={{ padding: '5px 8px', color: C.text, fontSize: 10 }}><AllocNoteCell row={r} maxWidth={360} /></td>
                            <td style={{ padding: '5px 8px', color: C.textMuted, fontSize: 9, maxWidth: 360,
                                          whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}
                                title={r.ALLOC_REMARKS || ''}>
                              {r.ALLOC_REMARKS
                                ? <span style={{ fontFamily: 'monospace' }}>{r.ALLOC_REMARKS}</span>
                                : dash}
                            </td>
                          </tr>
                        )
                      })}
                    </tbody>
                  </table>
                )}
              </div>
            </div>
          </div>
        )
      })()}

      {/* ═══════════ Store modal — per-store allocation breakdown ═══════════ */}
      {storeModalOpen && (() => {
        const items = [...(summary?.by_store || [])]
          .sort((a, b) => (b.alloc_qty || 0) - (a.alloc_qty || 0))
        // REQ/MBQ/ALLOC_QTY/HOLD_QTY are unit counts — round before display/export.
        const totalAlloc = Math.round(items.reduce((s, r) => s + (r.alloc_qty || 0), 0))
        const totalHold  = Math.round(items.reduce((s, r) => s + (r.hold_qty  || 0), 0))
        const totalReq   = Math.round(items.reduce((s, r) => s + (r.mj_req   || 0), 0))
        const hasReq = items.some(r => (r.mj_req || 0) > 0)

        const exportStoreExcel = () => {
          const data = items.map((r, i) => {
            const share  = totalAlloc > 0 ? parseFloat(((r.alloc_qty || 0) / totalAlloc * 100).toFixed(1)) : 0
            const reqPct = (r.mj_req || 0) > 0 ? parseFloat(((r.alloc_qty || 0) / r.mj_req * 100).toFixed(1)) : 0
            const row = {
              '#':         i + 1,
              STORE:       r.werks,
              ALLOC_QTY:   Math.round(r.alloc_qty || 0),
              HOLD_QTY:    Math.round(r.hold_qty  || 0),
            }
            if (hasReq) { row.REQ = Math.round(r.mj_req || 0); row['REQ%'] = reqPct }
            row.ROWS      = r.row_count || 0
            row['SHARE%'] = share
            return row
          })
          // Total row
          const tot = { '#': '', STORE: 'TOTAL', ALLOC_QTY: totalAlloc, HOLD_QTY: totalHold }
          if (hasReq) { tot.REQ = totalReq; tot['REQ%'] = totalReq > 0 ? parseFloat((totalAlloc / totalReq * 100).toFixed(1)) : 0 }
          tot.ROWS      = items.reduce((s, r) => s + (r.row_count || 0), 0)
          tot['SHARE%'] = 100
          data.push(tot)
          const ws = XLSX.utils.json_to_sheet(data)
          const wb = XLSX.utils.book_new()
          XLSX.utils.book_append_sheet(wb, ws, 'Store Allocation')
          XLSX.writeFile(wb, `store_allocation_${todayIst()}.xlsx`)
        }

        return (
          <div onClick={() => setStoreModalOpen(false)}
            style={{
              position: 'fixed', inset: 0, background: 'rgba(15,23,42,0.45)',
              display: 'flex', alignItems: 'center', justifyContent: 'center',
              zIndex: 1000,
            }}>
            <div onClick={(e) => e.stopPropagation()}
              style={{
                background: '#fff', borderRadius: 10, width: hasReq ? 760 : 640, maxWidth: '94vw',
                maxHeight: '82vh', display: 'flex', flexDirection: 'column',
                boxShadow: '0 12px 40px rgba(0,0,0,0.18)',
              }}>
              <div style={{
                display: 'flex', alignItems: 'center', justifyContent: 'space-between',
                padding: '12px 16px', borderBottom: '1px solid #e2e8f0',
              }}>
                <div>
                  <div style={{ fontSize: 13, fontWeight: 700, color: C.text }}>
                    Stores that received allocation ({items.length})
                  </div>
                  <div style={{ fontSize: 10, color: C.textMuted, marginTop: 2 }}>
                    Sorted by alloc qty · ALLOC {totalAlloc.toLocaleString()}
                    {totalHold > 0 ? ` · HOLD ${totalHold.toLocaleString()}` : ''}
                    {hasReq && totalReq > 0 ? ` · REQ ${totalReq.toLocaleString()} · fill ${(totalAlloc / totalReq * 100).toFixed(1)}%` : ''}
                  </div>
                </div>
                <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                  {canExport && (
                    <button onClick={exportStoreExcel} title="Export to Excel"
                      style={{ display: 'flex', alignItems: 'center', gap: 4, height: 28, padding: '0 10px', fontSize: 11, fontWeight: 600, background: '#16a34a', color: '#fff', border: 'none', borderRadius: 6, cursor: 'pointer' }}>
                      <Download size={12}/> Excel
                    </button>
                  )}
                  <button onClick={() => setStoreModalOpen(false)}
                    style={{ background: 'transparent', border: 'none', cursor: 'pointer', padding: 4, color: C.textSub }}>
                    <X size={16}/>
                  </button>
                </div>
              </div>
              <div style={{ overflow: 'auto', padding: '4px 0' }}>
                {items.length === 0 ? (
                  <div style={{ padding: 24, textAlign: 'center', fontSize: 11, color: C.textMuted }}>
                    No stores have received allocation yet.
                  </div>
                ) : (
                  <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 11 }}>
                    <thead style={{ position: 'sticky', top: 0, background: '#f8fafc' }}>
                      <tr style={{ color: C.textSub, fontSize: 9, letterSpacing: '.04em' }}>
                        <th style={{ padding: '6px 14px', textAlign: 'left', width: 36 }}>#</th>
                        <th style={{ padding: '6px 14px', textAlign: 'left' }}>STORE</th>
                        <th style={{ padding: '6px 14px', textAlign: 'right' }}>ALLOC QTY</th>
                        <th style={{ padding: '6px 14px', textAlign: 'right' }}>HOLD QTY</th>
                        {hasReq && <th style={{ padding: '6px 14px', textAlign: 'right' }}>REQ</th>}
                        {hasReq && <th style={{ padding: '6px 14px', textAlign: 'right', width: 70 }}>REQ %</th>}
                        <th style={{ padding: '6px 14px', textAlign: 'right' }}>ROWS</th>
                        <th style={{ padding: '6px 14px', textAlign: 'right', width: 60 }}>SHARE</th>
                      </tr>
                    </thead>
                    <tbody>
                      {items.map((r, i) => {
                        const share  = totalAlloc > 0 ? ((r.alloc_qty || 0) / totalAlloc * 100) : 0
                        const reqPct = (r.mj_req || 0) > 0 ? ((r.alloc_qty || 0) / r.mj_req * 100) : 0
                        return (
                          <tr key={r.werks} style={{ borderTop: '1px solid #f1f5f9' }}>
                            <td style={{ padding: '6px 14px', color: C.textMuted, fontVariantNumeric: 'tabular-nums' }}>{i + 1}</td>
                            <td style={{ padding: '6px 14px', fontWeight: 600, color: C.text }}>{r.werks}</td>
                            <td style={{ padding: '6px 14px', textAlign: 'right', fontVariantNumeric: 'tabular-nums' }}>
                              {Math.round(r.alloc_qty || 0).toLocaleString()}
                            </td>
                            <td style={{ padding: '6px 14px', textAlign: 'right', color: C.textSub, fontVariantNumeric: 'tabular-nums' }}>
                              {Math.round(r.hold_qty || 0).toLocaleString()}
                            </td>
                            {hasReq && (
                              <td style={{ padding: '6px 14px', textAlign: 'right', color: C.textSub, fontVariantNumeric: 'tabular-nums' }}>
                                {Math.round(r.mj_req || 0).toLocaleString()}
                              </td>
                            )}
                            {hasReq && (
                              <td style={{ padding: '6px 14px', textAlign: 'right' }}>
                                <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'flex-end', gap: 5 }}>
                                  <div style={{ width: 36, height: 4, background: '#e2e8f0', borderRadius: 2, overflow: 'hidden' }}>
                                    <div style={{ width: `${Math.min(100, reqPct)}%`, height: '100%', background: reqPct >= 90 ? '#10b981' : reqPct >= 60 ? '#f59e0b' : C.primary, borderRadius: 2 }}/>
                                  </div>
                                  <span style={{ color: C.textMuted, fontVariantNumeric: 'tabular-nums', minWidth: 34, textAlign: 'right' }}>
                                    {reqPct.toFixed(1)}%
                                  </span>
                                </div>
                              </td>
                            )}
                            <td style={{ padding: '6px 14px', textAlign: 'right', color: C.textMuted, fontVariantNumeric: 'tabular-nums' }}>
                              {(r.rows || 0).toLocaleString()}
                            </td>
                            <td style={{ padding: '6px 14px', textAlign: 'right', color: C.textMuted, fontVariantNumeric: 'tabular-nums' }}>
                              {share.toFixed(1)}%
                            </td>
                          </tr>
                        )
                      })}
                    </tbody>
                  </table>
                )}
              </div>
            </div>
          </div>
        )
      })()}
    </div>
  )
}
