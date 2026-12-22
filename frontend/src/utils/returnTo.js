// Where to go after the login: the page a link (e.g. in a Get Data failure mail) asked for
// while nobody was logged in, or whose session had ended. Kept for this tab only.
const KEY = 'ars.returnTo'

export function rememberReturn(path) {
  try {
    if (path && path.startsWith('/') && !path.startsWith('/login') && path !== '/') sessionStorage.setItem(KEY, path)
  } catch { /* storage blocked — the login just goes home */ }
}

// The remembered page (once), else '/'.
export function takeReturn() {
  try {
    const p = sessionStorage.getItem(KEY)
    sessionStorage.removeItem(KEY)
    return p && p.startsWith('/') && !p.startsWith('//') ? p : '/'
  } catch { return '/' }
}
