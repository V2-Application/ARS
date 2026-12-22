import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import path from 'path'
import { execSync } from 'child_process'

// Branch-aware version: read git once when Vite starts or builds, so the same
// code shows MAIN in the main folder and DEV in the dev folder. ARS_BRANCH
// overrides the branch when building where git is not available.
function git(args, fallback = '') {
  try {
    return execSync(`git ${args}`, { cwd: __dirname, stdio: ['ignore', 'pipe', 'ignore'] }).toString().trim()
  } catch {
    return fallback
  }
}

const changedFiles = git('status --porcelain')
const BUILD = {
  branch: process.env.ARS_BRANCH || git('rev-parse --abbrev-ref HEAD', 'unknown'),
  commit: git('rev-parse --short HEAD'),
  commitDate: git('log -1 --format=%cI'),
  changedFiles: changedFiles ? changedFiles.split('\n').length : 0,
  builtAt: new Date().toISOString(),
  codePath: path.resolve(__dirname),
}

// Header names on every table (user, 2026-11-30: "in every where existing and upcoming tables"): the page paths and
// every table header written in the code, read from src/ when Vite starts or builds (scripts/headerCatalog.mjs) —
// a new table is listed without registering it anywhere. virtual:header-routes is small (HeaderNamesLayer, every
// page); virtual:header-catalog is loaded only by Settings › Header names.
function headerCatalogPlugin() {
  const ROUTES = 'virtual:header-routes', CATALOG = 'virtual:header-catalog'
  const src = path.resolve(__dirname, 'src')
  let routes = null, catalog = null
  const lib = () => import('./scripts/headerCatalog.mjs')
  return {
    name: 'ars-header-catalog',
    resolveId(id) { return id === ROUTES || id === CATALOG ? '\0' + id : null },
    async load(id) {
      if (id === '\0' + ROUTES) {
        routes ||= await lib().then(m => m.buildRoutes(src)).catch(() => [])
        return `export default ${JSON.stringify(routes)}`
      }
      if (id === '\0' + CATALOG) {
        catalog ||= await lib().then(m => m.buildHeaderCatalog(src)).catch(e => ({ routes: [], tables: [], note: String(e) }))
        return `export default ${JSON.stringify(catalog)}`
      }
      return null
    },
    // dev: an edited page file is read again the next time the directory opens
    configureServer(server) {
      server.watcher.on('change', (f) => {
        if (!f.startsWith(src)) return
        catalog = null
        if (path.basename(f) === 'App.jsx') routes = null
        for (const id of [ROUTES, CATALOG]) {
          const m = server.moduleGraph.getModuleById('\0' + id)
          if (m) server.moduleGraph.invalidateModule(m)
        }
      })
    },
  }
}

export default defineConfig({
  plugins: [react(), headerCatalogPlugin()],
  define: {
    __ARS_BUILD__: JSON.stringify(BUILD),
  },
  resolve: {
    alias: { '@': path.resolve(__dirname, './src') }
  },
  server: {
    port: process.env.PORT ? Number(process.env.PORT) : 3001,
    host: true,
    strictPort: false,
    proxy: {
      // API_TARGET lets a second dev server point at a second backend; the default is unchanged.
      '/api': { target: process.env.API_TARGET || 'http://127.0.0.1:8080', changeOrigin: true, proxyTimeout:1200000 }
    },
    allowedHosts: ['ars.v2retail.net', 'arsv3.v2retail.net']
  },
  build: {
    target: 'es2020',
    chunkSizeWarningLimit: 600,
    rollupOptions: {
      output: {
        manualChunks: {
          'vendor-react': ['react', 'react-dom', 'react-router-dom'],
          'vendor-grid': ['ag-grid-community', 'ag-grid-react'],
          'vendor-utils': ['axios', 'zustand', 'react-hot-toast', 'date-fns'],
          'vendor-charts': ['recharts'],
        },
      },
    },
  },
  optimizeDeps: {
    include: ['react', 'react-dom', 'axios', 'zustand'],
  },
})
