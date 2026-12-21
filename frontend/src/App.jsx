import { useState, useEffect } from 'react'
import TrafficMap from './components/TrafficMap'
import PredictionModal from './components/PredictionModal'
import PredictionPanel from './components/PredictionPanel'
import AdminLogin from './pages/AdminLogin'
import AdminPage from './pages/AdminPage'
import ComparisonPage from './pages/ComparisonPage'
import { fetchHealth, fetchLocations, fetchPredictions } from './api'
import { getIstanbulSunTheme } from './utils/istanbulSunTheme'

export default function App() {
  const [page, setPage]             = useState('main') // 'main' | 'admin' | 'comparison'
  const [isAdminAuth, setIsAdminAuth] = useState(() => !!localStorage.getItem('admin_token'))
  const [health, setHealth]         = useState(null)
  const [locations, setLocations]   = useState([])
  const [modalOpen, setModalOpen]   = useState(false)
  const [preselect, setPreselect]   = useState(null)
  const [predResult, setPredResult] = useState(null)   // { result, locationName, locationCode, horizon }
  const [multiPredResult, setMultiPredResult] = useState(null) // { horizon, count, total, bySegmentId: { [id]: { density, code, name } } }
  const [predictionError, setPredictionError] = useState(null)
  const [loading, setLoading]       = useState(false)
  const [viewMode, setViewMode]     = useState('live') // 'live' | 'prediction'
  const [sunTheme, setSunTheme]     = useState(() => getIstanbulSunTheme())
  const [isMobileMenuOpen, setIsMobileMenuOpen] = useState(false)
  const [mobileMapControlsNode, setMobileMapControlsNode] = useState(null)

  // API sağlık + lokasyonlar + marker renkleri
  useEffect(() => {
    fetchHealth().then(setHealth).catch(() => setHealth({ status: 'error' }))
    fetchLocations().then(setLocations).catch(() => {})
  }, [])

  useEffect(() => {
    const syncTheme = () => setSunTheme(getIstanbulSunTheme())
    syncTheme()

    const intervalId = setInterval(syncTheme, 60 * 1000)
    return () => clearInterval(intervalId)
  }, [])

  useEffect(() => {
    const handleKeyDown = (event) => {
      if (event.key === 'Escape') setIsMobileMenuOpen(false)
    }

    window.addEventListener('keydown', handleKeyDown)
    return () => window.removeEventListener('keydown', handleKeyDown)
  }, [])

  useEffect(() => {
    const handleResize = () => {
      if (window.innerWidth > 820) setIsMobileMenuOpen(false)
    }

    window.addEventListener('resize', handleResize)
    return () => window.removeEventListener('resize', handleResize)
  }, [])

  async function handleModalSubmit({ location, horizon }) {
    setModalOpen(false)
    setLoading(true)
    setPredResult(null)
    setMultiPredResult(null)
    setPredictionError(null)
    setViewMode('live')
    try {
      if (location) {
        // Tek lokasyon: panel'i aç
        const data = await fetchPredictions(location, horizon)
        const result = Array.isArray(data) ? data[0] : data
        const loc = locations.find(l => l.code === location)
        setPredResult({
          result,
          locationName: loc?.name || location,
          locationCode: location,
          horizon,
          segmentId: loc?.segment_id ?? null,
          lat: loc?.lat ?? null,
          lon: loc?.lon ?? null,
          freeFlowKmh: loc?.free_flow_kmh ?? null,
        })
        setViewMode('prediction')
      } else {
        // Tüm lokasyonlar: paralel istek at, sonuçları segment_id → density map'ine topla
        const results = await Promise.allSettled(
          locations.map(async (l) => {
            const data = await fetchPredictions(l.code, horizon)
            const result = Array.isArray(data) ? data[0] : data
            return { loc: l, result }
          })
        )

        const entries = []
        const bySegmentId = {}
        let success = 0
        for (const r of results) {
          if (r.status !== 'fulfilled') continue
          const { loc, result } = r.value
          if (result?.density_index == null) continue
          success += 1
          const entry = {
            code: loc.code,
            name: loc.name,
            lat: loc.lat,
            lon: loc.lon,
            segmentId: loc.segment_id ?? null,
            density: result.density_index,
            freeFlowKmh: loc.free_flow_kmh ?? null,
            predictedSpeed: result.predicted_speed ?? null,
            predictedCount: result.predicted_count ?? null,
            confidence: result.confidence ?? null,
            targetTime: result.target_time ?? null,
          }
          entries.push(entry)
          if (loc.segment_id != null) {
            bySegmentId[loc.segment_id] = entry
          }
        }

        if (success === 0) {
          throw new Error('Hiçbir lokasyon için tahmin üretilemedi.')
        }

        setMultiPredResult({
          horizon,
          count: success,
          total: results.length,
          bySegmentId,
          entries,
        })
        setViewMode('prediction')
        if (success < results.length) {
          setPredictionError(`${success}/${results.length} lokasyon için tahmin üretildi.`)
        }
      }
    } catch (e) {
      console.error(e)
      setPredictionError(e.message || 'Tahmin alınamadı.')
    } finally {
      setLoading(false)
    }
  }

  function handlePanelClose() {
    setPredResult(null)
    setMultiPredResult(null)
    setPredictionError(null)
    setViewMode('live')
  }

  function goToComparison() {
    setIsMobileMenuOpen(false)
    setPage('comparison')
  }

  function goToAdmin() {
    setIsMobileMenuOpen(false)
    setPage('admin')
  }

  const isOk = health?.status === 'healthy'

  const headerControls = (
    <>
      {loading && <span className="header-loading">Tahmin üretiliyor…</span>}
      <button
        className="admin-back-btn header-action-btn"
        onClick={goToComparison}
      >
        📊 Karşılaştır
      </button>
      <button
        className="admin-back-btn header-action-btn"
        onClick={goToAdmin}
      >
        Admin
      </button>
      <span className={`badge header-status ${isOk ? 'ok' : 'err'}`}>
        <span className="dot" />
        {health ? (isOk ? 'API Sağlıklı' : 'API Hatalı') : 'Bağlanıyor…'}
      </span>
    </>
  )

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
    <div className={`app theme-${sunTheme.mode}`}>
      {/* Header */}
      <div className="header">
        <div className="brand">
          <img src="/logo.svg" alt="" className="brand-logo" width="36" height="36" />
          <div className="brand-text">
            <h1>İstanbul <span>Trafik Tahmin</span></h1>
            <p className="brand-tagline">Saatlik yoğunluk öngörüsü</p>
          </div>
        </div>
        <button
          type="button"
          className={`mobile-menu-btn${isMobileMenuOpen ? ' open' : ''}`}
          aria-label={isMobileMenuOpen ? 'Menüyü kapat' : 'Menüyü aç'}
          aria-expanded={isMobileMenuOpen}
          aria-controls="mobile-header-drawer"
          onClick={() => setIsMobileMenuOpen(open => !open)}
        >
          <span />
          <span />
          <span />
        </button>
        <div className="header-actions">
          {headerControls}
        </div>
      </div>

      {isMobileMenuOpen && (
        <div
          className="mobile-menu-overlay"
          onClick={() => setIsMobileMenuOpen(false)}
        >
          <aside
            id="mobile-header-drawer"
            className="mobile-menu-drawer"
            onClick={event => event.stopPropagation()}
          >
            <div className="mobile-menu-head">
              <strong>Menü</strong>
              <button
                type="button"
                className="mobile-menu-close"
                onClick={() => setIsMobileMenuOpen(false)}
              >
                Kapat
              </button>
            </div>
            <div className="mobile-menu-content">
              {headerControls}
              <div ref={setMobileMapControlsNode} className="mobile-menu-map-controls" />
            </div>
          </aside>
        </div>
      )}

      {/* Harita + yan panel */}
      <div className="map-layout">
        <div className="map-wrap">
          {predictionError && (
            <div className="prediction-error-banner">
              {predictionError}
            </div>
          )}
          <TrafficMap
            viewMode={viewMode}
            predResult={predResult}
            multiPredResult={multiPredResult}
            onViewModeChange={setViewMode}
            themeMode={sunTheme.mode}
            sunThemeLabel={sunTheme.label}
            sunsetLabel={sunTheme.sunsetLabel}
            mobileControlsTargetNode={mobileMapControlsNode}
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
            freeFlowKmh={predResult.freeFlowKmh}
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
