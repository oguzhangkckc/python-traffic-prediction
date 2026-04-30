import { useState, useEffect } from 'react'
import TrafficMap from './components/TrafficMap'
import PredictionModal from './components/PredictionModal'
import PredictionPanel from './components/PredictionPanel'
import AdminLogin from './pages/AdminLogin'
import AdminPage from './pages/AdminPage'
import ComparisonPage from './pages/ComparisonPage'
import { fetchHealth, fetchLocations, fetchPredictions } from './api'

export default function App() {
  const [page, setPage]             = useState('main') // 'main' | 'admin' | 'comparison'
  const [isAdminAuth, setIsAdminAuth] = useState(() => !!localStorage.getItem('admin_token'))
  const [health, setHealth]         = useState(null)
  const [locations, setLocations]   = useState([])
  const [modalOpen, setModalOpen]   = useState(false)
  const [preselect, setPreselect]   = useState(null)
  const [predResult, setPredResult] = useState(null)   // { result, locationName, locationCode, horizon }
  const [predictionError, setPredictionError] = useState(null)
  const [loading, setLoading]       = useState(false)
  const [viewMode, setViewMode]     = useState('live') // 'live' | 'prediction'

  // API sağlık + lokasyonlar + marker renkleri
  useEffect(() => {
    fetchHealth().then(setHealth).catch(() => setHealth({ status: 'error' }))
    fetchLocations().then(setLocations).catch(() => {})
  }, [])

  async function handleModalSubmit({ location, horizon }) {
    setModalOpen(false)
    setLoading(true)
    setPredResult(null)
    setPredictionError(null)
    setViewMode('live')
    try {
      const data = await fetchPredictions(location, horizon)
      const result = Array.isArray(data) ? data[0] : data
      const loc = locations.find(l => l.code === location)
      setPredResult({ result, locationName: loc?.name || location, locationCode: location, horizon, segmentId: loc?.segment_id ?? null })
      setViewMode('prediction')
    } catch (e) {
      console.error(e)
      setPredictionError(e.message || 'Tahmin alınamadı.')
    } finally {
      setLoading(false)
    }
  }

  function handlePanelClose() {
    setPredResult(null)
    setPredictionError(null)
    setViewMode('live')
  }

  const isOk = health?.status === 'healthy'

  // ── Comparison page ───────────────────────────────────────────────────────
  if (page === 'comparison') {
    return <ComparisonPage onBack={() => setPage('main')} />
  }

  // ── Admin page ────────────────────────────────────────────────────────────
  if (page === 'admin') {
    if (!isAdminAuth) {
      return (
        <AdminLogin
          onSuccess={() => setIsAdminAuth(true)}
        />
      )
    }
    return (
      <div className="admin-app">
        <div className="admin-header">
          <div className="admin-header-left">
            <button className="admin-back-btn" onClick={() => setPage('main')}>← Ana Sayfa</button>
            <span className="admin-header-title">Admin <span>Panel</span></span>
          </div>
          <button
            className="admin-logout-btn"
            onClick={() => { localStorage.removeItem('admin_token'); setIsAdminAuth(false); setPage('main') }}
          >
            Çıkış Yap
          </button>
        </div>
        <AdminPage
          onLogout={() => { setIsAdminAuth(false); setPage('main') }}
        />
      </div>
    )
  }

  return (
    <div className="app">
      {/* Header */}
      <div className="header">
        <h1>İstanbul <span>Trafik Tahmin</span></h1>
        <div style={{ display: 'flex', alignItems: 'center', gap: 12 }}>
          {loading && <span style={{ fontSize: '0.8rem', color: '#60a5fa' }}>Tahmin üretiliyor…</span>}
          <button
            className="admin-back-btn"
            onClick={() => setPage('comparison')}
            style={{ fontSize: '0.75rem', padding: '4px 10px' }}
          >
            📊 Karşılaştır
          </button>
          <button
            className="admin-back-btn"
            onClick={() => setPage('admin')}
            style={{ fontSize: '0.75rem', padding: '4px 10px' }}
          >
            Admin
          </button>
          <span className={`badge ${isOk ? 'ok' : 'err'}`}>
            <span className="dot" />
            {health ? (isOk ? 'API Sağlıklı' : 'API Hatalı') : 'Bağlanıyor…'}
          </span>
        </div>
      </div>

      {/* Harita + yan panel */}
      <div className="map-layout">
        <div className="map-wrap">
          {predictionError && (
            <div
              style={{
                position: 'absolute',
                top: 16,
                left: '50%',
                transform: 'translateX(-50%)',
                zIndex: 1200,
                maxWidth: 'min(680px, calc(100% - 32px))',
                padding: '10px 14px',
                borderRadius: 12,
                background: 'rgba(127, 29, 29, 0.92)',
                border: '1px solid rgba(248, 113, 113, 0.45)',
                color: '#fee2e2',
                fontSize: '0.85rem',
                lineHeight: 1.4,
                boxShadow: '0 12px 30px rgba(15, 23, 42, 0.28)',
                backdropFilter: 'blur(10px)',
              }}
            >
              {predictionError}
            </div>
          )}
          <TrafficMap
            viewMode={viewMode}
            predResult={predResult}
            onViewModeChange={setViewMode}
          />
          {/* Floating buton */}
          <button
            className="predict-fab"
            onClick={() => {
              setPredictionError(null)
              setPreselect(null)
              setModalOpen(true)
            }}
          >
            🔮 Tahmin Oluştur
          </button>
        </div>

        {predResult && (
          <PredictionPanel
            result={predResult.result}
            locationName={predResult.locationName}
            onClose={handlePanelClose}
          />
        )}
      </div>

      {/* Modal */}
      {modalOpen && (
        <PredictionModal
          locations={locations}
          preselect={preselect}
          onSubmit={handleModalSubmit}
          onClose={() => setModalOpen(false)}
        />
      )}
    </div>
  )
}
