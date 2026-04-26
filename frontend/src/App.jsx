import { useState, useEffect } from 'react'
import TrafficMap from './components/TrafficMap'
import PredictionModal from './components/PredictionModal'
import PredictionPanel from './components/PredictionPanel'
import { fetchHealth, fetchLocations, fetchPredictions } from './api'

export default function App() {
  const [health, setHealth]         = useState(null)
  const [locations, setLocations]   = useState([])
  const [markerPreds, setMarkerPreds] = useState({})  // { code: prediction }
  const [modalOpen, setModalOpen]   = useState(false)
  const [preselect, setPreselect]   = useState(null)
  const [predResult, setPredResult] = useState(null)   // { result, locationName, locationCode, horizon }
  const [loading, setLoading]       = useState(false)
  const [viewMode, setViewMode]     = useState('live') // 'live' | 'prediction'

  // API sağlık + lokasyonlar + marker renkleri
  useEffect(() => {
    fetchHealth().then(setHealth).catch(() => setHealth({ status: 'error' }))
    fetchLocations().then(locs => {
      setLocations(locs)
      // Her lokasyon için 1h tahmini çek → marker rengi
      locs.forEach(loc => {
        fetchPredictions(loc.code, 1)
          .then(d => {
            const pred = Array.isArray(d) ? d[0] : d
            setMarkerPreds(prev => ({ ...prev, [loc.code]: pred }))
          })
          .catch(() => {})
      })
    }).catch(() => {})
  }, [])

  function handleMarkerClick(code) {
    setPreselect(code)
    setModalOpen(true)
  }

  async function handleModalSubmit({ location, horizon }) {
    setModalOpen(false)
    setLoading(true)
    setPredResult(null)
    setViewMode('live')
    try {
      const data = await fetchPredictions(location, horizon)
      const result = Array.isArray(data) ? data[0] : data
      const loc = locations.find(l => l.code === location)
      setPredResult({ result, locationName: loc?.name || location, locationCode: location, horizon })
      setViewMode('prediction')
    } catch (e) {
      console.error(e)
    } finally {
      setLoading(false)
    }
  }

  function handlePanelClose() {
    setPredResult(null)
    setViewMode('live')
  }

  const isOk = health?.status === 'healthy'

  return (
    <div className="app">
      {/* Header */}
      <div className="header">
        <h1>İstanbul <span>Trafik Tahmin</span></h1>
        <div style={{ display: 'flex', alignItems: 'center', gap: 12 }}>
          {loading && <span style={{ fontSize: '0.8rem', color: '#60a5fa' }}>Tahmin üretiliyor…</span>}
          <span className={`badge ${isOk ? 'ok' : 'err'}`}>
            <span className="dot" />
            {health ? (isOk ? 'API Sağlıklı' : 'API Hatalı') : 'Bağlanıyor…'}
          </span>
        </div>
      </div>

      {/* Harita + yan panel */}
      <div className="map-layout">
        <div className="map-wrap">
          <TrafficMap
            viewMode={viewMode}
            predResult={predResult}
            onViewModeChange={setViewMode}
          />
          {/* Floating buton */}
          <button className="predict-fab" onClick={() => { setPreselect(null); setModalOpen(true) }}>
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
