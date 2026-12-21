/* eslint-disable react/prop-types */
import { useState, useEffect, useRef, useCallback, useMemo } from 'react'
import { createPortal } from 'react-dom'
import { MapContainer, TileLayer, GeoJSON, Circle, CircleMarker, Pane, Popup, useMap, useMapEvents } from 'react-leaflet'
import 'leaflet/dist/leaflet.css'
import { fetchSegmentForecast, fetchSegmentGeometry, fetchSegmentTraffic } from '../api'
import {
  CASING_COLOR,
  CASING_EXTRA_WEIGHT,
  CONGESTION_CLASSES,
  DARK_CASED_CLASSES,
  NO_DATA,
  congestionBarPct,
  congestionChipHtml,
  congestionChipStyle,
  congestionColor,
  congestionLabel,
  locationClass,
  locationSpeed,
} from '../utils/congestion'
import { getIbbMinVisibleZoom } from '../utils/ibbZoomSegments'
import { getAutomaticLayerForMode } from '../utils/istanbulSunTheme'

const ISTANBUL_CENTER = [41.081, 29.057]
const ISTANBUL_ZOOM = 14
// Kullanıcı İstanbul dışına çıkamasın / aşırı uzaklaştıramasın
const ISTANBUL_MIN_ZOOM = 11
// İlk açılışta güvenli bir bölge veriyoruz; gerçek sınır segment verisi gelince tamponlu hesaplanıyor.
const DEFAULT_MAP_BOUNDS = [
  [40.72, 27.90],
  [41.48, 30.12],
]
const MAP_BOUNDS_PADDING = { south: 0.08, west: 0.12, north: 0.05, east: 0.12 }
const MAP_BOUNDS_CLAMP = { south: 40.76, east: 29.98 }

const CARTO_API_KEY = import.meta.env.VITE_CARTO_API_KEY
// CARTO watermarks every tile requested without a key ("API KEY REQUIRED") since Aug 2026.
const cartoTileUrl = (style) =>
  `https://basemaps.cartocdn.com/rastertiles/${style}/{z}/{x}/{y}{r}.png` +
  (CARTO_API_KEY ? `?key=${encodeURIComponent(CARTO_API_KEY)}` : '')

const LAYERS = {
  dark: {
    label: '🌆 Akşam',
    url: cartoTileUrl('dark_all'),
    attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> &copy; <a href="https://carto.com/attributions">CARTO</a>',
  },
  standard: {
    label: '🌤️ Gündüz',
    url: cartoTileUrl('voyager'),
    attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> &copy; <a href="https://carto.com/attributions">CARTO</a>',
  },
  satellite: {
    label: '🛰️ Uydu',
    url: 'https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}',
    attribution: '&copy; <a href="https://www.esri.com/">Esri</a>',
  },
}

// Segmente bağlı olmayan lokasyonlarda nokta yerine tahmin bölgesi çiziyoruz.
// İstersek tek tek merkez/radius override edebiliyoruz.
const DEFAULT_ZONE_RADIUS_METERS = 180
const DEFAULT_ZONE_MARKER_OFFSETS = {
  gidis: [0.00005, -0.00024],
  donus: [-0.00005, 0.00024],
}

const PREDICTION_ZONE_OVERRIDES = {
  CAGLAYAN: {
    label: 'Çağlayan Tahmin Bölgesi',
    center: [41.0685, 28.9785],
    radiusMeters: 180,
  },
  D100_KARTAL: {
    label: 'Kartal Tahmin Bölgesi',
    center: [40.9060, 29.2105],
    radiusMeters: 180,
  },
  D100_KOZYATAGI: {
    label: 'Kozyatağı Tahmin Bölgesi',
    center: [40.9809, 29.0950],
    radiusMeters: 210,
  },
  KUMKAPI: {
    label: 'Kumkapı Tahmin Bölgesi',
    center: [41.0025, 28.9685],
    radiusMeters: 180,
  },
}

const FORECAST_HORIZONS = [
  { min: 0, label: 'Şimdi' },
  { min: 15, label: '+15 dk' },
  { min: 30, label: '+30 dk' },
  { min: 60, label: '+1 sa' },
  { min: 120, label: '+2 sa' },
  { min: 180, label: '+3 sa' },
  { min: 360, label: '+6 sa' },
  { min: 720, label: '+12 sa' },
  { min: 1440, label: '+24 sa' },
]
// Worker tahmini 15 dk'da bir yeniler; Redis'teki kopya 1 saat sonra düşer (o zaman canlıya dönülür)
const FORECAST_REFRESH_MS = 5 * 60 * 1000
const SERVED_LABELS = { model: 'model', persistence: 'persistence', profile: 'profil' }
const ISTANBUL_TZ = 'Europe/Istanbul'

function istanbulClock(iso) {
  return new Date(iso).toLocaleTimeString('tr-TR', { hour: '2-digit', minute: '2-digit', timeZone: ISTANBUL_TZ })
}

function istanbulDay(date) {
  return date.toLocaleDateString('tr-TR', { timeZone: ISTANBUL_TZ })
}

function formatForecastTarget(iso) {
  const target = new Date(iso)
  if (istanbulDay(target) === istanbulDay(new Date())) return istanbulClock(iso)
  const day = target.toLocaleDateString('tr-TR', { day: 'numeric', month: 'short', timeZone: ISTANBUL_TZ })
  return `${day} ${istanbulClock(iso)}`
}

function parseForecast(data) {
  const bySeg = new Map()
  for (const row of Array.isArray(data?.segments) ? data.segments : []) {
    if (!Array.isArray(row) || !Number.isFinite(row[0])) continue
    bySeg.set(row[0], { speed: row[1], cls: row[2] })
  }
  return {
    horizon: data.horizon_min,
    version: data.version,
    served: data.served,
    targetStart: data.target_start,
    issuedAt: data.issued_at,
    bySeg,
  }
}

// Segment uzunluğu (metre) — GeoJSON koordinatları [lon, lat] sırasında geliyor.
function segmentLengthMeters(coordinates) {
  let total = 0
  for (let i = 1; i < coordinates.length; i++) {
    const [lon1, lat1] = coordinates[i - 1]
    const [lon2, lat2] = coordinates[i]
    const dLat = (lat2 - lat1) * 111_320
    const dLon = (lon2 - lon1) * 111_320 * Math.cos((lat1 * Math.PI) / 180)
    total += Math.hypot(dLat, dLon)
  }
  return total
}

// IBB kovası dışında kalan segmentler için uzunluğa göre fallback zoom seviyesi.
function minZoomForLength(meters) {
  if (meters >= 1600) return 11
  if (meters >= 800) return 12
  if (meters >= 320) return 13
  if (meters >= 140) return 14
  if (meters >= 60) return 15
  return 16
}

function minZoomForSegment(segmentId, coordinates) {
  return getIbbMinVisibleZoom(segmentId) ?? minZoomForLength(segmentLengthMeters(coordinates))
}

function ZoomWatcher({ onZoomChange }) {
  const map = useMapEvents({
    zoomend: () => onZoomChange(map.getZoom()),
  })
  return null
}

function MaxBoundsController({ bounds }) {
  const map = useMap()

  useEffect(() => {
    map.setMaxBounds(bounds)
  }, [map, bounds])

  return null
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

function computeMapBounds(geoMap) {
  let minLat = Infinity
  let minLon = Infinity
  let maxLat = -Infinity
  let maxLon = -Infinity

  for (const geo of geoMap.values()) {
    const coordinates = geo?.coordinates ?? []
    for (const [lat, lon] of coordinates) {
      if (!Number.isFinite(lat) || !Number.isFinite(lon)) continue
      minLat = Math.min(minLat, lat)
      minLon = Math.min(minLon, lon)
      maxLat = Math.max(maxLat, lat)
      maxLon = Math.max(maxLon, lon)
    }
  }

  if (![minLat, minLon, maxLat, maxLon].every(Number.isFinite)) {
    return DEFAULT_MAP_BOUNDS
  }

  return [
    [
      Math.max(MAP_BOUNDS_CLAMP.south, Math.min(DEFAULT_MAP_BOUNDS[0][0], minLat - MAP_BOUNDS_PADDING.south)),
      Math.min(DEFAULT_MAP_BOUNDS[0][1], minLon - MAP_BOUNDS_PADDING.west),
    ],
    [
      Math.max(DEFAULT_MAP_BOUNDS[1][0], maxLat + MAP_BOUNDS_PADDING.north),
      Math.min(MAP_BOUNDS_CLAMP.east, Math.max(DEFAULT_MAP_BOUNDS[1][1], maxLon + MAP_BOUNDS_PADDING.east)),
    ],
  ]
}

function getPredictionZoneKey(code) {
  if (typeof code !== 'string') return null
  return code.replace(/_DONUS$/, '')
}

function getPredictionDirection(code) {
  return typeof code === 'string' && code.endsWith('_DONUS') ? 'donus' : 'gidis'
}

function getPredictionZoneLabel(entry) {
  const raw = entry?.name || entry?.code || 'Tahmin'
  const baseLabel = raw
    .replace(/\s*-\s*Gidiş$/i, '')
    .replace(/\s*-\s*Dönüş$/i, '')
  return `${baseLabel} Tahmin Bölgesi`
}

function buildPredictionZone(entries) {
  if (!Array.isArray(entries) || entries.length === 0) return null

  const first = entries[0]
  const key = getPredictionZoneKey(first.code)
  if (!key) return null

  const override = PREDICTION_ZONE_OVERRIDES[key] ?? {}
  const validEntries = entries.filter(e => Number.isFinite(e.lat) && Number.isFinite(e.lon))
  const fallbackCenter = validEntries.length > 0
    ? [
      validEntries.reduce((sum, e) => sum + e.lat, 0) / validEntries.length,
      validEntries.reduce((sum, e) => sum + e.lon, 0) / validEntries.length,
    ]
    : null
  const center = override.center ?? fallbackCenter
  if (!center) return null

  return {
    key,
    label: override.label ?? getPredictionZoneLabel(first),
    center,
    radiusMeters: override.radiusMeters ?? DEFAULT_ZONE_RADIUS_METERS,
    markerOffsets: override.markerOffsets ?? DEFAULT_ZONE_MARKER_OFFSETS,
  }
}

function buildPredictionZoneMap(entries) {
  const groups = new Map()

  for (const entry of entries) {
    const key = getPredictionZoneKey(entry.code)
    if (!key) continue
    const list = groups.get(key) ?? []
    list.push(entry)
    groups.set(key, list)
  }

  const zones = new Map()
  for (const [key, groupedEntries] of groups) {
    const zone = buildPredictionZone(groupedEntries)
    if (zone) zones.set(key, zone)
  }

  return zones
}

function getZoneMarkerCenter(entry, zone, fallbackLat, fallbackLon) {
  if (!zone) return [fallbackLat, fallbackLon]

  const direction = getPredictionDirection(entry.code)
  const offset = zone.markerOffsets?.[direction] ?? [0, 0]

  return [
    zone.center[0] + offset[0],
    zone.center[1] + offset[1],
  ]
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
        min_zoom:        minZoomForSegment(segId, coordinates),
      },
      geometry: { type: 'LineString', coordinates },
    })
  }
  return { type: 'FeatureCollection', features }
}

export default function TrafficMap({ viewMode, predResult, multiPredResult, onViewModeChange, themeMode, sunThemeLabel, sunsetLabel, mobileControlsTargetNode }) {
  const automaticLayer = getAutomaticLayerForMode(themeMode)
  const [activeLayer, setActiveLayer]   = useState(() => automaticLayer)
  const [isLayerPinned, setIsLayerPinned] = useState(false)
  const [isLegendOpen, setIsLegendOpen] = useState(true)
  const [geojson, setGeojson]           = useState(null)
  const [geojsonKey, setGeojsonKey]     = useState(0)
  const [mapBounds, setMapBounds]       = useState(DEFAULT_MAP_BOUNDS)
  const [zoom, setZoom]                 = useState(ISTANBUL_ZOOM)
  const [updatedAt, setUpdatedAt]       = useState(null)
  const [horizon, setHorizon]           = useState(0)
  const [forecast, setForecast]         = useState(null)
  const [forecastError, setForecastError] = useState(null)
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
        setMapBounds(computeMapBounds(map))
        loadTraffic()
        intervalId = setInterval(loadTraffic, 60 * 1000)
      })
      .catch(err => console.warn('Geometry alınamadı:', err))

    return () => {
      cancelled = true
      clearInterval(intervalId)
    }
  }, [loadTraffic])

  useEffect(() => {
    setForecast(null)
    setForecastError(null)
    if (horizon === 0) return undefined

    let cancelled = false
    const load = () => {
      fetchSegmentForecast(horizon)
        .then(data => {
          if (cancelled) return
          const next = parseForecast(data)
          // Aynı tur yeniden gelince state değişmesin: yeni Map GeoJSON'u yeniden kurar, açık popup kapanır
          setForecast(prev => (prev && prev.issuedAt === next.issuedAt && prev.horizon === next.horizon ? prev : next))
          setForecastError(null)
        })
        .catch(err => {
          if (cancelled) return
          setForecast(null)
          setForecastError(err?.status === 404 ? 'Bu ufukta güncel tahmin yok' : 'Tahmin alınamadı')
        })
    }
    load()
    const intervalId = setInterval(load, FORECAST_REFRESH_MS)
    return () => {
      cancelled = true
      clearInterval(intervalId)
    }
  }, [horizon])

  const predSegmentId = predResult?.segmentId ?? null
  const predCls = predResult ? locationClass(predResult.result?.density_index, predResult.freeFlowKmh) : null
  const multiBySegmentId = multiPredResult?.bySegmentId ?? null
  const showForecast = viewMode === 'live' && horizon > 0 && forecast?.horizon === horizon
  const forecastBySeg = showForecast ? forecast.bySeg : null

  // Segmentin çizilen sınıfı ve kalınlığı; null → gizli
  const lineFor = useCallback((feature) => {
    const isPred = viewMode === 'prediction'
    const segId  = feature.properties.segment_id

    // Tek lokasyon highlight
    if (isPred && predSegmentId !== null && segId === predSegmentId) {
      return { cls: predCls, weight: 7, opacity: 1 }
    }
    // Çoklu tahmin highlight'ı (tüm bilinen segment'ler)
    if (isPred && multiBySegmentId && multiBySegmentId[segId]) {
      const e = multiBySegmentId[segId]
      return { cls: locationClass(e.density, e.freeFlowKmh), weight: 7, opacity: 1 }
    }
    // Tahmin modunda highlight olmayan canlı veri tamamen gizlensin
    if (isPred) return null
    // Zoom-bağlı render: bu zoom için fazla "ince" olan yollar gizlensin
    if ((feature.properties.min_zoom ?? 0) > zoom) return null
    const cls = forecastBySeg
      ? (forecastBySeg.get(segId)?.cls ?? null)
      : feature.properties.congestion_class
    return { cls, weight: 3, opacity: 0.85 }
  }, [viewMode, predCls, predSegmentId, multiBySegmentId, zoom, forecastBySeg])

  const styleFeature = useCallback((feature) => {
    const line = lineFor(feature)
    if (!line) return { opacity: 0, fillOpacity: 0, weight: 0, interactive: false }
    return { color: congestionColor(line.cls), weight: line.weight, opacity: line.opacity }
  }, [lineFor])

  const casingActive = activeLayer !== 'standard'
  const casing = useMemo(() => {
    if (!casingActive || !geojson) return null
    const features = []
    for (const f of geojson.features) {
      const line = lineFor(f)
      if (line && DARK_CASED_CLASSES.has(line.cls)) {
        features.push({ ...f, properties: { ...f.properties, casingWeight: line.weight + CASING_EXTRA_WEIGHT } })
      }
    }
    if (!features.length) return null
    // react-leaflet GeoJSON data değişince yeniden çizmez; küme değişince key ile yeniden kurulur
    const key = `${viewMode}:${features.map(f => f.properties.segment_id).join(',')}`
    return { key, data: { type: 'FeatureCollection', features } }
  }, [casingActive, geojson, lineFor, viewMode])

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
  }, [viewMode, predResult, multiPredResult, forecastBySeg])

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
    const multiPred = (viewMode === 'prediction' && multiBySegmentId)
      ? multiBySegmentId[segment_id]
      : null
    const predSegCls = isPredSegment
      ? predCls
      : multiPred ? locationClass(multiPred.density, multiPred.freeFlowKmh) : null
    const color = congestionColor(isPredSegment || multiPred ? predSegCls : congestion_class)
    const speed  = speed_kmh != null ? `~${speed_kmh.toFixed(0)} km/h` : '—'
    const segForecast = forecastBySeg ? forecastBySeg.get(segment_id) : null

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
            <span style="color:var(--popup-body);font-size:0.8rem">${congestionChipHtml(predSegCls)} %${pct}</span>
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
            <div style="height:100%;border-radius:3px;background:${color};width:${congestionBarPct(predSegCls)}%"></div>
          </div>
        </div>
      `, { autoClose: false, closeOnClick: false })
      leafletLayer.openPopup()
    } else if (multiPred && multiPredResult) {
      const pct = Math.round((multiPred.density ?? 0) * 100)
      const spd = multiPred.predictedSpeed ?? locationSpeed(multiPred.density)
      const speedTxt = spd != null ? `~${Math.round(spd)} km/h` : '—'
      leafletLayer.bindPopup(`
        <div style="font-family:-apple-system,sans-serif;min-width:190px">
          <div style="font-weight:700;margin-bottom:4px;color:var(--popup-title);font-size:0.9rem">📊 Tahmin</div>
          <div style="color:var(--popup-muted);font-size:0.75rem;margin-bottom:10px">${multiPred.name || multiPred.code}</div>
          <div style="display:flex;justify-content:space-between;margin-bottom:4px">
            <span style="color:var(--popup-muted);font-size:0.8rem">Ufuk</span>
            <span style="color:#60a5fa;font-weight:600;font-size:0.8rem">${multiPredResult.horizon} saat sonra</span>
          </div>
          <div style="display:flex;justify-content:space-between;margin-bottom:4px">
            <span style="color:var(--popup-muted);font-size:0.8rem">Yoğunluk</span>
            <span style="color:var(--popup-body);font-size:0.8rem">${congestionChipHtml(predSegCls)} %${pct}</span>
          </div>
          <div style="display:flex;justify-content:space-between;margin-bottom:8px">
            <span style="color:var(--popup-muted);font-size:0.8rem">Hız tahmini</span>
            <span style="color:var(--popup-body);font-size:0.8rem">${speedTxt}</span>
          </div>
          <div style="height:5px;border-radius:3px;background:var(--popup-track);overflow:hidden">
            <div style="height:100%;border-radius:3px;background:${color};width:${congestionBarPct(predSegCls)}%"></div>
          </div>
        </div>
      `)
    } else if (forecastBySeg) {
      const fCls = segForecast?.cls ?? null
      const fColor = congestionColor(fCls)
      const fSpeed = Number.isFinite(segForecast?.speed) ? `~${Math.round(segForecast.speed)} km/h` : '—'
      leafletLayer.bindPopup(`
        <div style="font-family:-apple-system,sans-serif;min-width:190px">
          <div style="font-weight:700;margin-bottom:4px;color:var(--popup-title);font-size:0.9rem">Segment #${segment_id}</div>
          ${district ? `<div style="color:var(--popup-muted);font-size:0.78rem;margin-bottom:8px">${district}</div>` : ''}
          <div style="display:flex;justify-content:space-between;margin-bottom:4px">
            <span style="color:var(--popup-muted);font-size:0.8rem">Tahmin</span>
            <span style="color:#60a5fa;font-weight:600;font-size:0.8rem">${formatForecastTarget(forecast.targetStart)} için</span>
          </div>
          <div style="display:flex;justify-content:space-between;margin-bottom:4px">
            <span style="color:var(--popup-muted);font-size:0.8rem">Durum</span>
            <span>${congestionChipHtml(fCls)}</span>
          </div>
          <div style="display:flex;justify-content:space-between;margin-bottom:4px">
            <span style="color:var(--popup-muted);font-size:0.8rem">Hız tahmini</span>
            <span style="color:var(--popup-body);font-size:0.8rem">${fSpeed}</span>
          </div>
          <div style="display:flex;justify-content:space-between;margin-bottom:6px">
            <span style="color:var(--popup-muted);font-size:0.8rem">Tahminci</span>
            <span style="color:var(--popup-body);font-size:0.8rem">${SERVED_LABELS[forecast.served] ?? forecast.served}</span>
          </div>
          <div style="margin-top:4px;height:5px;border-radius:3px;background:var(--popup-track);overflow:hidden">
            <div style="height:100%;border-radius:3px;background:${fColor};width:${congestionBarPct(fCls)}%"></div>
          </div>
        </div>
      `)
    } else {
      leafletLayer.bindPopup(`
        <div style="font-family:-apple-system,sans-serif;min-width:170px">
          <div style="font-weight:700;margin-bottom:8px;color:var(--popup-title);font-size:0.9rem">Segment #${segment_id}</div>
          ${district ? `<div style="color:var(--popup-muted);font-size:0.78rem;margin-bottom:8px">${district}</div>` : ''}
          <div style="display:flex;justify-content:space-between;margin-bottom:4px">
            <span style="color:var(--popup-muted);font-size:0.8rem">Durum</span>
            <span>${congestionChipHtml(congestion_class)}</span>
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
            <div style="height:100%;border-radius:3px;background:${color};width:${congestionBarPct(congestion_class)}%"></div>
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

  function renderPredictionZone(zone) {
    return (
      <Circle
        key={`pred-zone-${zone.key}`}
        center={zone.center}
        radius={zone.radiusMeters}
        pathOptions={{
          color: '#2563eb',
          weight: 2,
          fillColor: '#60a5fa',
          fillOpacity: 0.08,
          dashArray: '6 6',
        }}
      >
        <Popup>
          <div style={{ fontFamily: '-apple-system,sans-serif', minWidth: 200 }}>
            <div style={{ fontWeight: 700, marginBottom: 4, color: 'var(--popup-title)', fontSize: '0.9rem' }}>
              📍 {zone.label}
            </div>
            <div style={{ color: 'var(--popup-muted)', fontSize: '0.8rem', lineHeight: 1.45 }}>
              Bu alan, tahmini tek bir yol pimine değil bölgesel bir odak noktasına yerleştirir.
            </div>
          </div>
        </Popup>
      </Circle>
    )
  }

  function renderFloatingPredictionMarker(entry, horizon, center) {
    const pct = Math.round((entry.density ?? 0) * 100)
    const cls = locationClass(entry.density, entry.freeFlowKmh)
    const color = congestionColor(cls)
    const spd = entry.predictedSpeed ?? locationSpeed(entry.density)
    const speedTxt = spd != null ? `~${Math.round(spd)} km/h` : '—'
    const isDonus = entry.code.endsWith('_DONUS')
    const directionLabel = isDonus ? 'Dönüş' : 'Gidiş'

    return (
      <CircleMarker
        key={`pred-marker-${entry.code}`}
        center={center}
        radius={10}
        pathOptions={{
          color: '#0b1220',
          weight: 2,
          fillColor: color,
          fillOpacity: 0.95,
        }}
      >
        <Popup>
          <div style={{ fontFamily: '-apple-system,sans-serif', minWidth: 190 }}>
            <div style={{ fontWeight: 700, marginBottom: 4, color: 'var(--popup-title)', fontSize: '0.9rem' }}>
              📊 Tahmin · {directionLabel}
            </div>
            <div style={{ color: 'var(--popup-muted)', fontSize: '0.75rem', marginBottom: 10 }}>
              {entry.name || entry.code}
            </div>
            <div style={{ display: 'flex', justifyContent: 'space-between', marginBottom: 4 }}>
              <span style={{ color: 'var(--popup-muted)', fontSize: '0.8rem' }}>Ufuk</span>
              <span style={{ color: '#60a5fa', fontWeight: 600, fontSize: '0.8rem' }}>
                {horizon} saat sonra
              </span>
            </div>
            <div style={{ display: 'flex', justifyContent: 'space-between', marginBottom: 4 }}>
              <span style={{ color: 'var(--popup-muted)', fontSize: '0.8rem' }}>Yoğunluk</span>
              <span style={{ color: 'var(--popup-body)', fontSize: '0.8rem' }}>
                <span style={{ ...congestionChipStyle(cls), fontSize: '0.78rem' }}>{congestionLabel(cls)}</span> %{pct}
              </span>
            </div>
            {entry.predictedCount != null && (
              <div style={{ display: 'flex', justifyContent: 'space-between', marginBottom: 4 }}>
                <span style={{ color: 'var(--popup-muted)', fontSize: '0.8rem' }}>Araç tahmini</span>
                <span style={{ color: 'var(--popup-body)', fontSize: '0.8rem' }}>{entry.predictedCount}</span>
              </div>
            )}
            <div style={{ display: 'flex', justifyContent: 'space-between', marginBottom: 8 }}>
              <span style={{ color: 'var(--popup-muted)', fontSize: '0.8rem' }}>Hız tahmini</span>
              <span style={{ color: 'var(--popup-body)', fontSize: '0.8rem' }}>{speedTxt}</span>
            </div>
            <div style={{ height: 5, borderRadius: 3, background: 'var(--popup-track)', overflow: 'hidden' }}>
              <div style={{ height: '100%', borderRadius: 3, background: color, width: `${congestionBarPct(cls)}%` }} />
            </div>
          </div>
        </Popup>
      </CircleMarker>
    )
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
            {[...CONGESTION_CLASSES, NO_DATA].map(c => (
              <div key={c.label} className="legend-row">
                <span
                  className="legend-dot"
                  style={{
                    background: c.color,
                    boxShadow: casingActive && DARK_CASED_CLASSES.has(c.cls) ? `0 0 0 2px ${CASING_COLOR}` : undefined,
                  }}
                />{c.label}
              </div>
            ))}
            {updatedAt && (
              <div className="legend-updated">
                🕐 Canlı {updatedAt.toLocaleTimeString('tr-TR', { hour: '2-digit', minute: '2-digit' })}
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

  function renderHorizonBar(placement) {
    if (viewMode !== 'live') return null
    const wrapperClass = placement === 'drawer'
      ? 'horizon-bar drawer-control'
      : 'horizon-bar map-control'

    return (
      <div className={wrapperClass} role="group" aria-label="Tahmin ufku">
        {FORECAST_HORIZONS.map(h => (
          <button
            key={h.min}
            type="button"
            className={`horizon-btn${horizon === h.min ? ' active' : ''}`}
            aria-pressed={horizon === h.min}
            onClick={() => setHorizon(h.min)}
          >
            {h.label}
          </button>
        ))}
      </div>
    )
  }

  function renderForecastStatus() {
    if (viewMode !== 'live' || horizon === 0) return null
    if (showForecast) {
      return (
        <div className="forecast-status" role="status">
          <strong>Tahmin: {formatForecastTarget(forecast.targetStart)} için</strong>
          {' · '}{forecast.version}
          {' · '}son güncelleme {istanbulClock(forecast.issuedAt)}
          {' · '}tahminci: {SERVED_LABELS[forecast.served] ?? forecast.served}
        </div>
      )
    }
    return (
      <div className="forecast-status fallback" role="status">
        {forecastError ? `${forecastError} · canlı gösteriliyor` : 'Tahmin yükleniyor… · canlı gösteriliyor'}
      </div>
    )
  }

  const mobileDrawerControls = mobileControlsTargetNode
    ? createPortal(
      <div className="mobile-map-controls-panel">
        {renderHorizonBar('drawer')}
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
      minZoom={ISTANBUL_MIN_ZOOM}
      maxBounds={DEFAULT_MAP_BOUNDS}
      maxBoundsViscosity={0.85}
      style={{ height: '100%', width: '100%' }}
      ref={mapRef}
    >
      <TileLayer attribution={layer.attribution} url={layer.url} key={activeLayer} />
      <MaxBoundsController bounds={mapBounds} />
      <ZoomWatcher onZoomChange={setZoom} />

      <Pane name="segment-casing" style={{ zIndex: 399 }}>
        {casing && (
          <GeoJSON
            key={casing.key}
            data={casing.data}
            interactive={false}
            style={f => ({ color: CASING_COLOR, weight: f.properties.casingWeight, opacity: 0.9 })}
          />
        )}
      </Pane>

      {geojson && (
        <GeoJSON
          key={geojsonKey}
          ref={geojsonRef}
          data={geojson}
          style={styleFeature}
          onEachFeature={onEachFeature}
        />
      )}

      {viewMode === 'prediction' && predResult && predSegmentId == null && (() => {
        const entry = {
          code: predResult.locationCode,
          name: predResult.locationName,
          lat: predResult.lat ?? null,
          lon: predResult.lon ?? null,
          density: predResult.result?.density_index ?? null,
          freeFlowKmh: predResult.freeFlowKmh ?? null,
          predictedSpeed: predResult.result?.predicted_speed ?? null,
          predictedCount: predResult.result?.predicted_count ?? null,
        }
        const zone = buildPredictionZone([entry])
        if (!zone) return null

        return (
          <>
            {renderPredictionZone(zone)}
            {renderFloatingPredictionMarker(
              entry,
              predResult.horizon,
              getZoneMarkerCenter(entry, zone, zone.center[0], zone.center[1]),
            )}
          </>
        )
      })()}

      {viewMode === 'prediction' && multiPredResult && (() => {
        const markers = multiPredResult.entries
          .filter(e => e.segmentId == null && Number.isFinite(e.lat) && Number.isFinite(e.lon))
        const zonesByKey = buildPredictionZoneMap(markers)

        // Aynı (lat,lon)'da kaç giriş var → çakışan çiftleri simetrik kaydır
        const groupCounts = new Map()
        for (const e of markers) {
          const key = `${e.lat.toFixed(4)},${e.lon.toFixed(4)}`
          groupCounts.set(key, (groupCounts.get(key) || 0) + 1)
        }
        // ~70m doğu/batı offset (Istanbul enleminde 0.0008° lon ≈ 67m)
        const OFFSET = 0.0008

        return (
          <>
            {Array.from(zonesByKey.values()).map(zone => renderPredictionZone(zone))}
            {markers.map(e => {
              const zone = zonesByKey.get(getPredictionZoneKey(e.code))
              if (zone) {
                return renderFloatingPredictionMarker(
                  e,
                  multiPredResult.horizon,
                  getZoneMarkerCenter(e, zone, e.lat, e.lon),
                )
              }

              const key = `${e.lat.toFixed(4)},${e.lon.toFixed(4)}`
              const isDonus = e.code.endsWith('_DONUS')
              let centerLon = e.lon
              if ((groupCounts.get(key) || 0) > 1) {
                centerLon += isDonus ? OFFSET : -OFFSET
              }

              return renderFloatingPredictionMarker(
                e,
                multiPredResult.horizon,
                [e.lat, centerLon],
              )
            })}
          </>
        )
      })()}

      {renderLayerSwitcher('map')}
      {renderLegend('map')}
      {renderHorizonBar('map')}
      {renderForecastStatus()}
      {mobileDrawerControls}

      {(predResult || multiPredResult) && (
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
            📊 Tahmin · {(predResult?.horizon ?? multiPredResult?.horizon)}s
            {multiPredResult && !predResult && ` · ${multiPredResult.count}/${multiPredResult.total} lokasyon`}
          </button>
        </div>
      )}
    </MapContainer>
  )
}
