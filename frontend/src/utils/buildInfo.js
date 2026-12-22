// Branch-aware version info. __ARS_BUILD__ is injected by vite.config.js from
// git when Vite starts or builds: { branch, commit, commitDate, changedFiles,
// builtAt, codePath }. The backend's own info comes from /system/build-info.

import { fmtDateTime, fmtDate as istDate } from '@/utils/istTime'

export const BUILD = typeof __ARS_BUILD__ !== 'undefined'
  ? __ARS_BUILD__
  : { branch: 'unknown', commit: '', commitDate: '', changedFiles: 0, builtAt: '', codePath: '' }

const isKnown = (b) => !!b && b !== 'unknown' && b !== 'HEAD'

// main / dev get fixed colours; any other branch is "feature"; no git = "unknown".
const toneFor = (b) => (b === 'main' ? 'main' : b === 'dev' ? 'dev' : isKnown(b) ? 'feature' : 'unknown')

// Badge text: last segment of the branch (feature/fix-do -> FIX-DO), kept short.
const shortName = (b, max = 12) => {
  const s = (b || 'unknown').split('/').pop()
  return (s.length > max ? s.slice(0, max - 1) + '…' : s).toUpperCase()
}

const fmtDate = (iso) => fmtDateTime(iso, { seconds: false, fallback: '' })
const fmtDay = (iso) => istDate(iso, { fallback: '' }).slice(0, 6) // "17 Oct"

const joinDot = (...parts) => parts.filter(Boolean).join(' · ')

/**
 * Everything the sidebar and footer show, from the frontend build plus the
 * backend payload (null until loaded). showPaths = SUPER_ADMIN: code paths and
 * database lines; the backend only sends those to SUPER_ADMIN anyway.
 */
export function describeBuild(backend, showPaths) {
  const fe = BUILD
  const release = backend?.release || null      // the version PROD recorded last (What's New)
  const mismatch = !!backend && isKnown(backend.branch) && isKnown(fe.branch) && backend.branch !== fe.branch

  const label = mismatch ? `${shortName(fe.branch, 8)} / ${shortName(backend.branch, 8)}` : shortName(fe.branch)
  const shortLabel = mismatch
    ? `${shortName(fe.branch).charAt(0)}/${shortName(backend.branch).charAt(0)}`
    : shortName(fe.branch).charAt(0)

  const lines = [
    'FRONTEND',
    `Branch: ${joinDot(fe.branch || 'unknown', fe.commit, fmtDate(fe.commitDate))}`,
    showPaths && fe.codePath && `Code path: ${fe.codePath}`,
    `Mode: ${import.meta.env.DEV ? 'DEV server (hot reload)' : 'PROD build'}`,
    `Built: ${fmtDate(fe.builtAt) || '-'}`,
    `Local edits: ${fe.changedFiles ? `yes (${fe.changedFiles} files)` : 'no'}`,
    '',
    'BACKEND',
  ]
  if (backend) {
    const db = backend.database
    lines.push(
      `Branch: ${joinDot(backend.branch || 'unknown', backend.commit)}${mismatch ? '  ⚠ differs from frontend' : ''}`,
      showPaths && backend.code_path && `Code path: ${backend.code_path}`,
      release?.version && `Version: ${release.version}${backend.records_versions ? '' : ' (as recorded by PROD)'}`,
      `Environment: ${backend.environment || ''}`,
      showPaths && db && `Database: ${db.server} · ${db.system_database} / ${db.data_database}`,
      showPaths && backend.started_at && `Started: ${fmtDate(backend.started_at)}`,
    )
  } else {
    lines.push('No build info (backend not reachable, or older than this badge)')
  }

  return {
    version: release?.version ? `v${release.version}` : backend?.app_version ? `v${backend.app_version}` : '',
    release,
    tone: mismatch ? 'mismatch' : toneFor(fe.branch),
    label,
    shortLabel,
    mismatch,
    commitLine: fe.commit ? joinDot(fe.commit, fmtDay(fe.commitDate)) : '',
    tooltip: lines.filter(l => l !== false && l != null).join('\n'),
  }
}
