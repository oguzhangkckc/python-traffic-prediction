/* eslint-disable react/prop-types */
import { useState } from 'react'
import { adminLogin } from '../api'

export default function AdminLogin({ onSuccess }) {
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [error, setError]       = useState('')
  const [loading, setLoading]   = useState(false)

  async function handleSubmit(e) {
    e.preventDefault()
    setLoading(true)
    setError('')
    try {
      const data = await adminLogin(username, password)
      localStorage.setItem('admin_token', data.access_token)
      onSuccess()
    } catch (err) {
      setError(err.message || 'Giriş başarısız')
    } finally {
      setLoading(false)
    }
  }

  return (
    <div className="admin-login-wrap">
      <form className="admin-login-card" onSubmit={handleSubmit}>
        <div className="admin-login-logo">
          <span className="admin-login-icon">🔐</span>
          <h2>Admin Paneli</h2>
          <p>Istanbul Trafik Tahmin Sistemi</p>
        </div>

        <div className="admin-field">
          <label className="admin-label">Kullanıcı Adı</label>
          <input
            className="admin-input"
            type="text"
            value={username}
            onChange={e => setUsername(e.target.value)}
            placeholder="admin"
            autoFocus
            autoComplete="username"
          />
        </div>

        <div className="admin-field">
          <label className="admin-label">Parola</label>
          <input
            className="admin-input"
            type="password"
            value={password}
            onChange={e => setPassword(e.target.value)}
            placeholder="••••••••"
            autoComplete="current-password"
          />
        </div>

        {error && <div className="admin-error">{error}</div>}

        <button className="btn-primary admin-login-btn" type="submit" disabled={loading || !username || !password}>
          {loading ? 'Giriş yapılıyor…' : 'Giriş Yap'}
        </button>
      </form>
    </div>
  )
}
