/* eslint-disable react/prop-types */
import { useState, useEffect, useRef, useCallback } from 'react'
import { createPortal } from 'react-dom'
import { MapContainer, TileLayer, GeoJSON } from 'react-leaflet'
import 'leaflet/dist/leaflet.css'
import { fetchSegmentGeometry, fetchSegmentTraffic } from '../api'
import { getAutomaticLayerForMode } from '../utils/istanbulSunTheme'

const ISTANBUL_CENTER = [41.081, 29.057]
const ISTANBUL_ZOOM = 14

const LAYERS = {
  dark: {
    label: '🌆 Akşam',
    url: 'https://{s}.basemaps.cartocdn.com/dark_all/{z}/{x}/{y}{r}.png',
    attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> &copy; <a href="https://carto.com/attributions">CARTO</a>',
  },
  standard: {
    label: '🌤️ Gündüz',
    url: 'https://{s}.basemaps.cartocdn.com/rastertiles/voyager/{z}/{x}/{y}{r}.png',
    attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> &copy; <a href="https://carto.com/attributions">CARTO</a>',
  },
  satellite: {
    label: '🛰️ Uydu',
    url: 'https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}',
    attribution: '&copy; <a href="https://www.esri.com/">Esri</a>',
  },
}

function congestionColor(cls) {
  if (cls === 1) return '#22c55e'
  if (cls === 2) return '#a3e635'
  if (cls === 3) return '#f97316'
  if (cls === 4) return '#dc2626'
  return '#475569'
}

function densityColor(density) {
  if (density == null) return '#475569'
  const cls = density < 0.25 ? 1 : density < 0.5 ? 2 : density < 0.75 ? 3 : 4
  return congestionColor(cls)
}

function normalizeCoordinates(coordinates) {
  if (!Array.isArray(coordinates)) return null

  const validPoints = coordinates.filter(point => (
    Array.isArray(point) &&
    point.length >= 2 &&
    Number.isFinite(point[0]) &&
    Number.isFinite(point[1])
  ))

  return validPoints.length >= 2 ? validPoints : null
}

// geometry Map + traffic Map → GeoJSON FeatureCollection
function buildGeoJSON(geoMap, trafficMap) {
  const features = []
  for (const [segId, geo] of geoMap) {
    const coordinates = normalizeCoordinates(geo?.coordinates)
    if (!coordinates) continue

    const t = trafficMap.get(segId) ?? {}
    features.push({
      type: 'Feature',
      properties: {
        segment_id:      segId,
        district:        geo.district,
        congestion_class: t.congestion_class ?? null,
        speed_kmh:       t.speed_kmh ?? null,
        data_time:       t.data_time ?? null,
      },
      geometry: { type: 'LineString', coordinates },
    })
  }
  return { type: 'FeatureCollection', features }
}

export default function TrafficMap({ viewMode, predResult, onViewModeChange, themeMode, sunThemeLabel, sunsetLabel, mobileControlsTargetNode }) {
  const automaticLayer = getAutomaticLayerForMode(themeMode)
  const [activeLayer, setActiveLayer]   = useState(() => automaticLayer)
  const [isLayerPinned, setIsLayerPinned] = useState(false)
  const [isLegendOpen, setIsLegendOpen] = useState(true)
  const [geojson, setGeojson]           = useState(null)
  const [geojsonKey, setGeojsonKey]     = useState(0)
  const [updatedAt, setUpdatedAt]       = useState(null)
  const layer       = LAYERS[activeLayer]
  const geojsonRef  = useRef(null)
  const mapRef      = useRef(null)

  const geoMapRef     = useRef(new Map())
  const trafficMapRef = useRef(new Map())

  useEffect(() => {
    if (!isLayerPinned) setActiveLayer(automaticLayer)
  }, [automaticLayer, isLayerPinned])

  const rebuildAndSet = useCallback(() => {
    if (geoMapRef.current.size === 0 || trafficMapRef.current.size === 0) return
    const nextGeojson = buildGeoJSON(geoMapRef.current, trafficMapRef.current)
    setGeojson(nextGeojson.features.length > 0 ? nextGeojson : null)
    setGeojsonKey(k => k + 1)
  }, [])

  const loadTraffic = useCallback(() => {
    fetchSegmentTraffic()
      .then(data => {
        const map = new Map()
        const segments = Array.isArray(data?.segments) ? data.segments : []
        for (const s of segments) {
          if (!s || !Number.isFinite(s.segment_id)) continue
          map.set(s.segment_id, s)
        }
        trafficMapRef.current = map
        if (data.updated_at) setUpdatedAt(new Date(data.updated_at))
        rebuildAndSet()
      })
      .catch(err => console.warn('Traffic alınamadı:', err))
  }, [rebuildAndSet])

  // Geometry yüklenir → traffic başlar → her dakika yenilenir
  useEffect(() => {
    let intervalId
    let cancelled = false

    fetchSegmentGeometry()
      .then(data => {
        if (cancelled) return

        const map = new Map()
        const segments = Array.isArray(data?.segments) ? data.segments : []

        for (const row of segments) {
          if (!Array.isArray(row) || row.length < 3) continue

          const [segId, district, coordinates] = row
          const normalized = normalizeCoordinates(coordinates)
          if (!Number.isFinite(segId) || !normalized) continue

          map.set(segId, { district, coordinates: normalized })
        }

        geoMapRef.current = map
        loadTraffic()
        intervalId = setInterval(loadTraffic, 60 * 1000)
      })
      .catch(err => console.warn('Geometry alınamadı:', err))

    return () => {
      cancelled = true
      clearInterval(intervalId)
    }
  }, [loadTraffic])

  const CONGESTION_LABELS = { 1: 'Açık', 2: 'Akıcı', 3: 'Yoğun', 4: 'Çok Yoğun' }

  const predSegmentId = predResult?.segmentId ?? null

  const styleFeature = useCallback((feature) => {
    const isPred      = viewMode === 'prediction'
    const isHighlight = isPred && predSegmentId !== null &&
                        feature.properties.segment_id === predSegmentId
    if (isHighlight) {
      return { color: densityColor(predResult?.result?.density_index), weight: 7, opacity: 1 }
    }
    const color = congestionColor(feature.properties.congestion_class)
    return { color, weight: isPred ? 2 : 3, opacity: isPred ? 0.22 : 0.85 }
  }, [viewMode, predResult, predSegmentId])

  // Hover handler'ları onEachFeature'da stale closure yakalıyor → ref ile her zaman güncel oku
  const viewModeRef    = useRef(viewMode)
  const styleFeatureRef = useRef(styleFeature)
  useEffect(() => { viewModeRef.current = viewMode }, [viewMode])
  useEffect(() => { styleFeatureRef.current = styleFeature }, [styleFeature])

  useEffect(() => {
    if (!geojsonRef.current) return
    geojsonRef.current.setStyle(styleFeature)
  }, [styleFeature])

  // viewMode / tahmin değişince GeoJSON'u remount et: onEachFeature yeniden çalışıp
  // her segmentin popup'ını güncel state ile bind eder (yoksa stale closure ile canlı
  // popup açılıyor, dakikalık loadTraffic tikini bekleniyor).
  useEffect(() => {
    setGeojsonKey(k => k + 1)
  }, [viewMode, predResult])

  // Container boyutu değişince (DevTools açma/kapama vb.) haritayı yeniden boyutlandır
  useEffect(() => {
    if (!mapRef.current) return
    const container = mapRef.current.getContainer()
    const observer = new ResizeObserver(() => mapRef.current?.invalidateSize())
    observer.observe(container)
    return () => observer.disconnect()
  }, [])

  function onEachFeature(feature, leafletLayer) {
    if (!feature?.properties) return

    const { segment_id, district, congestion_class, speed_kmh, data_time } = feature.properties
    const isPredSegment = viewMode === 'prediction' && predSegmentId === segment_id
    const color  = isPredSegment
      ? densityColor(predResult?.result?.density_index)
      : congestionColor(congestion_class)
    const label  = CONGESTION_LABELS[congestion_class] ?? 'Veri yok'
    const speed  = speed_kmh != null ? `~${speed_kmh.toFixed(0)} km/h` : '—'

    if (isPredSegment && predResult?.result) {
      const r = predResult.result
      const pct = Math.round((r.density_index ?? 0) * 100)
      leafletLayer.bindPopup(`
        <div style="font-family:-apple-system,sans-serif;min-width:190px">
          <div style="font-weight:700;margin-bottom:4px;color:var(--popup-title);font-size:0.9rem">📊 Tahmin</div>
          <div style="color:var(--popup-muted);font-size:0.75rem;margin-bottom:10px">${predResult.locationName}</div>
          <div style="display:flex;justify-content:space-between;margin-bottom:4px">
            <span style="color:var(--popup-muted);font-size:0.8rem">Ufuk</span>
            <span style="color:#60a5fa;font-weight:600;font-size:0.8rem">${predResult.horizon} saat sonra</span>
          </div>
          <div style="display:flex;justify-content:space-between;margin-bottom:4px">
            <span style="color:var(--popup-muted);font-size:0.8rem">Yoğunluk</span>
            <span style="color:${color};font-weight:600;font-size:0.8rem">%${pct}</span>
          </div>
          ${r.predicted_count != null ? `
          <div style="display:flex;justify-content:space-between;margin-bottom:4px">
            <span style="color:var(--popup-muted);font-size:0.8rem">Araç tahmini</span>
            <span style="color:var(--popup-body);font-size:0.8rem">${r.predicted_count}</span>
          </div>` : ''}
          <div style="display:flex;justify-content:space-between;margin-bottom:8px">
            <span style="color:var(--popup-muted);font-size:0.8rem">Güven</span>
            <span style="color:#a78bfa;font-size:0.8rem">%${Math.round((r.confidence ?? 0) * 100)}</span>
          </div>
          <div style="height:5px;border-radius:3px;background:var(--popup-track);overflow:hidden">
            <div style="height:100%;border-radius:3px;background:${color};width:${pct}%"></div>
          </div>
        </div>
      `, { autoClose: false, closeOnClick: false })
      leafletLayer.openPopup()
    } else {
      leafletLayer.bindPopup(`
        <div style="font-family:-apple-system,sans-serif;min-width:170px">
          <div style="font-weight:700;margin-bottom:8px;color:var(--popup-title);font-size:0.9rem">Segment #${segment_id}</div>
          ${district ? `<div style="color:var(--popup-muted);font-size:0.78rem;margin-bottom:8px">${district}</div>` : ''}
          <div style="display:flex;justify-content:space-between;margin-bottom:4px">
            <span style="color:var(--popup-muted);font-size:0.8rem">Durum</span>
            <span style="color:${color};font-weight:600;font-size:0.8rem">${label}</span>
          </div>
          <div style="display:flex;justify-content:space-between;margin-bottom:4px">
            <span style="color:var(--popup-muted);font-size:0.8rem">Hız</span>
            <span style="color:var(--popup-body);font-size:0.8rem">${speed}</span>
          </div>
          ${data_time ? `
          <div style="display:flex;justify-content:space-between;margin-bottom:6px">
            <span style="color:var(--popup-muted);font-size:0.8rem">Veri saati</span>
            <span style="color:#60a5fa;font-size:0.8rem;font-weight:600">${data_time}</span>
          </div>` : ''}
          <div style="margin-top:4px;height:5px;border-radius:3px;background:var(--popup-track);overflow:hidden">
            <div style="height:100%;border-radius:3px;background:${color};width:${congestion_class ? (congestion_class / 4) * 100 : 0}%"></div>
          </div>
        </div>
      `)
    }

    leafletLayer.on('mouseover', () => {
      // Tahmin modunda hiçbir segment hover'da değişmesin (canlı veri parlamasın, tahmin sönmesin)
      if (viewModeRef.current === 'prediction') return
      leafletLayer.setStyle({ weight: 5, opacity: 1 })
    })
    leafletLayer.on('mouseout', () => {
      if (viewModeRef.current === 'prediction') return
      leafletLayer.setStyle(styleFeatureRef.current(feature))
    })
  }

  function renderLayerSwitcher(placement) {
    const wrapperClass = placement === 'drawer'
      ? 'layer-switcher drawer-control'
      : 'layer-switcher map-control'

    return (
      <div className={wrapperClass}>
        {Object.entries(LAYERS).map(([key, l]) => (
          <button
            key={key}
            className={`layer-btn${activeLayer === key ? ' active' : ''}`}
            onClick={() => {
              setActiveLayer(key)
              setIsLayerPinned(key !== automaticLayer)
            }}
          >
            {l.label}
          </button>
        ))}
      </div>
    )
  }

  function renderLegend(placement) {
    const legendBodyId = `traffic-legend-body-${placement}`
    const wrapperClass = placement === 'drawer'
      ? `legend drawer-control${isLegendOpen ? '' : ' collapsed'}`
      : `legend map-control${isLegendOpen ? '' : ' collapsed'}`

    return (
      <div className={wrapperClass}>
        <button
          type="button"
          className="legend-toggle"
          aria-expanded={isLegendOpen}
          aria-controls={legendBodyId}
          onClick={() => setIsLegendOpen(open => !open)}
        >
          <span className="legend-title">Trafik Durumu</span>
          <span className="legend-toggle-label">{isLegendOpen ? 'Gizle' : 'Göster'}</span>
        </button>

        {isLegendOpen && (
          <div id={legendBodyId} className="legend-body">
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
            <div className="legend-updated">
              🌇 {sunThemeLabel} modu · Gün batımı {sunsetLabel}
            </div>
          </div>
        )}
      </div>
    )
  }

  const mobileDrawerControls = mobileControlsTargetNode
    ? createPortal(
      <div className="mobile-map-controls-panel">
        {renderLayerSwitcher('drawer')}
        {renderLegend('drawer')}
      </div>,
      mobileControlsTargetNode,
    )
    : null

  return (
    <MapContainer
      center={ISTANBUL_CENTER}
      zoom={ISTANBUL_ZOOM}
      style={{ height: '100%', width: '100%' }}
      ref={mapRef}
    >
      <TileLayer attribution={layer.attribution} url={layer.url} key={activeLayer} />

      {geojson && (
        <GeoJSON
          key={geojsonKey}
          ref={geojsonRef}
          data={geojson}
          style={styleFeature}
          onEachFeature={onEachFeature}
        />
      )}

      {renderLayerSwitcher('map')}
      {renderLegend('map')}
      {mobileDrawerControls}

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
