/* eslint-disable react/prop-types */
import { useState, useEffect, useRef } from 'react'
import { MapContainer, TileLayer, GeoJSON } from 'react-leaflet'
import 'leaflet/dist/leaflet.css'
import { fetchLiveSegments } from '../api'

const ISTANBUL_CENTER = [41.081, 29.057]
const ISTANBUL_ZOOM = 14

const LAYERS = {
  dark: {
    label: '🌑 Gece',
    url: 'https://{s}.basemaps.cartocdn.com/dark_all/{z}/{x}/{y}{r}.png',
    attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> &copy; <a href="https://carto.com/attributions">CARTO</a>',
  },
  standard: {
    label: '🗺️ Standart',
    url: 'https://{s}.basemaps.cartocdn.com/rastertiles/voyager/{z}/{x}/{y}{r}.png',
    attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> &copy; <a href="https://carto.com/attributions">CARTO</a>',
  },
  satellite: {
    label: '🛰️ Uydu',
    url: 'https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}',
    attribution: '&copy; <a href="https://www.esri.com/">Esri</a>',
  },
}

// congestion_class → renk (IBB skalasına göre)
function congestionColor(cls) {
  if (cls === 1) return '#22c55e'   // Açık — yeşil
  if (cls === 2) return '#a3e635'   // Akıcı — lime
  if (cls === 3) return '#f97316'   // Yoğun — turuncu
  if (cls === 4) return '#dc2626'   // Çok Yoğun — koyu kırmızı
  return '#475569'                  // Veri yok — gri
}

export default function TrafficMap({ viewMode, predResult, onViewModeChange }) {
  const [activeLayer, setActiveLayer] = useState('dark')
  const [geojson, setGeojson] = useState(null)
  const [geojsonKey, setGeojsonKey] = useState(0)
  const [updatedAt, setUpdatedAt] = useState(null)
  const layer = LAYERS[activeLayer]
  const geojsonRef = useRef(null)

  // 5 dakikada bir canlı segment verisini çek
  useEffect(() => {
    function load() {
      fetchLiveSegments()
        .then(data => {
          setGeojson(data)
          setGeojsonKey(k => k + 1)
          if (data.updated_at) setUpdatedAt(new Date(data.updated_at))
        })
        .catch(err => console.warn('Segment verisi alınamadı:', err))
    }
    load()
    const interval = setInterval(load, 5 * 60 * 1000)
    return () => clearInterval(interval)
  }, [])

  // viewMode değişince segment opaklığını güncelle (full re-render olmadan)
  useEffect(() => {
    if (!geojsonRef.current) return
    const isPred = viewMode === 'prediction'
    geojsonRef.current.setStyle(feature => {
      const color = congestionColor(feature.properties.congestion_class)
      return { color, weight: isPred ? 2 : 3, opacity: isPred ? 0.28 : 0.85 }
    })
  }, [viewMode])

  const CONGESTION_LABELS = { 1: 'Açık', 2: 'Orta', 3: 'Yoğun', 4: 'Tıkanık' }

  function styleFeature(feature) {
    const color = congestionColor(feature.properties.congestion_class)
    const isPred = viewMode === 'prediction'
    return { color, weight: isPred ? 2 : 3, opacity: isPred ? 0.28 : 0.85 }
  }

  function onEachFeature(feature, leafletLayer) {
    const { segment_id, district, congestion_class, speed_kmh, data_time } = feature.properties
    const color = congestionColor(congestion_class)
    const label = CONGESTION_LABELS[congestion_class] ?? 'Veri yok'
    const speed = speed_kmh != null ? `~${speed_kmh.toFixed(0)} km/h` : '—'

    leafletLayer.bindPopup(`
      <div style="font-family:-apple-system,sans-serif;min-width:170px">
        <div style="font-weight:700;margin-bottom:8px;color:#f8fafc;font-size:0.9rem">
          Segment #${segment_id}
        </div>
        ${district ? `<div style="color:#94a3b8;font-size:0.78rem;margin-bottom:8px">${district}</div>` : ''}
        <div style="display:flex;justify-content:space-between;margin-bottom:4px">
          <span style="color:#94a3b8;font-size:0.8rem">Durum</span>
          <span style="color:${color};font-weight:600;font-size:0.8rem">${label}</span>
        </div>
        <div style="display:flex;justify-content:space-between;margin-bottom:4px">
          <span style="color:#94a3b8;font-size:0.8rem">Hız</span>
          <span style="color:#e2e8f0;font-size:0.8rem">${speed}</span>
        </div>
        ${data_time ? `
        <div style="display:flex;justify-content:space-between;margin-bottom:6px">
          <span style="color:#94a3b8;font-size:0.8rem">Veri saati</span>
          <span style="color:#60a5fa;font-size:0.8rem;font-weight:600">${data_time}</span>
        </div>` : ''}
        <div style="margin-top:4px;height:5px;border-radius:3px;background:#0f172a;overflow:hidden">
          <div style="height:100%;border-radius:3px;background:${color};width:${congestion_class ? (congestion_class / 4) * 100 : 0}%"></div>
        </div>
      </div>
    `)

    leafletLayer.on('mouseover', () => leafletLayer.setStyle({ weight: 5, opacity: 1 }))
    leafletLayer.on('mouseout', () => leafletLayer.setStyle({ weight: 3, opacity: 0.85 }))
  }

  return (
    <MapContainer
      center={ISTANBUL_CENTER}
      zoom={ISTANBUL_ZOOM}
      style={{ height: '100%', width: '100%' }}
    >
      <TileLayer attribution={layer.attribution} url={layer.url} key={activeLayer} />

      {/* Canlı trafik segmentleri */}
      {geojson && (
        <GeoJSON
          key={geojsonKey}
          ref={geojsonRef}
          data={geojson}
          style={styleFeature}
          onEachFeature={onEachFeature}
        />
      )}

      {/* Layer switcher */}
      <div className="layer-switcher">
        {Object.entries(LAYERS).map(([key, l]) => (
          <button
            key={key}
            className={`layer-btn${activeLayer === key ? ' active' : ''}`}
            onClick={() => setActiveLayer(key)}
          >
            {l.label}
          </button>
        ))}
      </div>

      {/* Lejant + güncelleme zamanı */}
      <div className="legend">
        <div className="legend-row"><span className="legend-dot" style={{ background: '#22c55e' }} />Açık</div>
        <div className="legend-row"><span className="legend-dot" style={{ background: '#a3e635' }} />Akıcı</div>
        <div className="legend-row"><span className="legend-dot" style={{ background: '#f97316' }} />Yoğun</div>
        <div className="legend-row"><span className="legend-dot" style={{ background: '#dc2626' }} />Çok Yoğun</div>
        <div className="legend-row"><span className="legend-dot" style={{ background: '#475569' }} />Veri Yok</div>
        {updatedAt && (
          <div className="legend-updated">
            🕐 {updatedAt.toLocaleTimeString('tr-TR', { hour: '2-digit', minute: '2-digit' })}
          </div>
        )}
      </div>

      {/* Mod toggle — tahmin yapılınca belirir */}
      {predResult && (
        <div className="mode-toggle">
          <button
            className={`mode-btn${viewMode === 'live' ? ' active-live' : ''}`}
            onClick={() => onViewModeChange('live')}
          >
            <span className="live-dot" />
            Canlı
          </button>
          <button
            className={`mode-btn${viewMode === 'prediction' ? ' active-pred' : ''}`}
            onClick={() => onViewModeChange('prediction')}
          >
            📊 Tahmin · {predResult.horizon}s
          </button>
        </div>
      )}

    </MapContainer>
  )
}
