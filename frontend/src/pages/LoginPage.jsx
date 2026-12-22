import { useState } from 'react'
import { useNavigate, Navigate } from 'react-router-dom'
import { Lock, User } from 'lucide-react'
import useAuthStore from '@/store/authStore'
import { takeReturn } from '@/utils/returnTo'

export default function LoginPage() {
  const { login, loading, isAuthenticated } = useAuthStore()
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const navigate = useNavigate()

  if (isAuthenticated) return <Navigate to="/" replace />

  const handleSubmit = async (e) => {
    e.preventDefault()
    const ok = await login(username, password)
    if (ok) navigate(takeReturn(), { replace: true })   // the page a mail link asked for, else home
  }

  return (
    <div className="min-h-screen flex items-center justify-center bg-gradient-to-br from-slate-900 via-slate-800 to-slate-900">
      <div className="w-full max-w-sm">
        <div className="text-center mb-6">
          <img src="/v2-logo.png" alt="V2" className="w-14 h-14 object-contain mx-auto mb-3 drop-shadow-lg" />
          <h1 className="text-2xl font-bold text-white">ARS</h1>
          <p className="text-slate-400 text-[12px] mt-0.5">Auto Replenishment System</p>
        </div>
        <form onSubmit={handleSubmit} className="card p-6 space-y-4">
          <div>
            <label className="label" htmlFor="login_id">Username or mobile number</label>
            <div className="relative">
              <User size={14} className="absolute left-3 top-1/2 -translate-y-1/2 text-gray-400" />
              <input id="login_id" type="text" value={username} onChange={e => setUsername(e.target.value)} className="input pl-9" placeholder="Username or 10 digit mobile number" autoComplete="username" required autoFocus />
            </div>
          </div>
          <div>
            <label className="label">Password</label>
            <div className="relative">
              <Lock size={14} className="absolute left-3 top-1/2 -translate-y-1/2 text-gray-400" />
              <input type="password" value={password} onChange={e => setPassword(e.target.value)} className="input pl-9" placeholder="Enter password" required />
            </div>
          </div>
          <button type="submit" disabled={loading} className="btn-primary w-full">
            {loading ? 'Signing in...' : 'Sign In'}
          </button>
        </form>
      </div>
    </div>
  )
}
