/* eslint-disable react/prop-types */
import { useState, useEffect, useRef } from 'react'
import { fetchComparison, fetchLocations } from '../api'
import { congestionChipStyle, congestionLabel, locationClass } from '../utils/congestion'

const LOCATION_CODE = 'FSM_AVRUPA'
const LOCATION_NAME = 'FSM Boğaz Köprüsü – Avrupa Girişi'

const W = 900
const H = 360
const PAD = { top: 24, right: 24, bottom: 48, left: 52 }
const INNER_W = W - PAD.left - PAD.right
const INNER_H = H - PAD.top - PAD.bottom

function toPoints(data, minT, maxT) {
  if (!data.length) return ''
  return data
    .map(({ time, density }) => {
      const t = new Date(time).getTime()
      const x = PAD.left + ((t - minT) / (maxT - minT)) * INNER_W
      const y = PAD.top + (1 - density) * INNER_H
      return `${x.toFixed(1)},${y.toFixed(1)}`
    })
    .join(' ')
}

function formatHour(ts) {
  const d = new Date(ts)
  return `${String(d.getHours()).padStart(2, '0')}:00`
}

function formatFull(isoStr) {
  const d = new Date(isoStr)
  return d.toLocaleString('tr-TR', { day: '2-digit', month: 'short', hour: '2-digit', minute: '2-digit' })
}

export default function ComparisonPage({ onBack }) {
  const [data, setData]       = useState(null)
  const [error, setError]     = useState(null)
  const [loading, setLoading] = useState(true)
  const [tooltip, setTooltip] = useState(null)
  const [freeFlowKmh, setFreeFlowKmh] = useState(null)
  const svgRef = useRef(null)

  useEffect(() => {
    fetchComparison(LOCATION_CODE)
      .then(setData)
      .catch(e => setError(e.message))
      .finally(() => setLoading(false))
    // Alınamazsa sınıf eski yoğunluk eşiklerine düşer
    fetchLocations()
      .then(locs => setFreeFlowKmh(locs.find(l => l.code === LOCATION_CODE)?.free_flow_kmh ?? null))
      .catch(() => {})
  }, [])

  const densityText = density => {
    const cls = locationClass(density, freeFlowKmh)
    return (
      <>
        {Math.round(density * 100)}% <span style={congestionChipStyle(cls)}>{congestionLabel(cls)}</span>
      </>
    )
  }

  const actual    = data?.actual    ?? []
  const predicted = data?.predicted ?? []
  const allTimes  = [...actual, ...predicted].map(p => new Date(p.time).getTime())
  const minT = allTimes.length ? Math.min(...allTimes) : 0
  const maxT = allTimes.length ? Math.max(...allTimes) : 1

  // X ekseni tick'leri — her 4 saatte bir
  const xTicks = []
  if (allTimes.length) {
    const step = 4 * 60 * 60 * 1000
    let t = minT
    while (t <= maxT + step / 2) {
      xTicks.push(t)
      t += step
    }
  }

  // Y ekseni tick'leri — 0%, 25%, 50%, 75%, 100%
  const yTicks = [0, 0.25, 0.5, 0.75, 1.0]

  function handleMouseMove(e) {
    if (!svgRef.current || !allTimes.length) return
    const rect = svgRef.current.getBoundingClientRect()
    const scaleX = W / rect.width
    const mx = (e.clientX - rect.left) * scaleX
    const ratio = Math.max(0, Math.min(1, (mx - PAD.left) / INNER_W))
    const hoverT = minT + ratio * (maxT - minT)

    const closest = (arr) => arr.reduce((best, p) => {
      const diff = Math.abs(new Date(p.time).getTime() - hoverT)
      return diff < best.diff ? { p, diff } : best
    }, { p: null, diff: Infinity }).p

    const a = closest(actual)
    const pr = closest(predicted)
    setTooltip({ x: mx, a, pr })
  }

  return (
    <div className="comparison-page">
      <div className="comparison-header">
        <button className="admin-back-btn" onClick={onBack}>← Ana Sayfa</button>
        <h2>Yoğunluk Karşılaştırması <span>{LOCATION_NAME}</span></h2>
        <span className="comparison-subtitle">Son 24 saat — Gerçek vs Tahmin</span>
      </div>

      <div className="comparison-body">
        {loading && <div className="comparison-status">Veriler yükleniyor…</div>}
        {error   && <div className="comparison-status error">{error}</div>}

        {!loading && !error && (
          <>
            <div className="comparison-legend">
              <span><span className="legend-dot" style={{ background: '#60a5fa' }} />Gerçek Yoğunluk</span>
              <span><span className="legend-dot" style={{ background: '#fb923c' }} />Tahmin (1s ufku)</span>
            </div>

            <div className="chart-wrap">
              <svg
                ref={svgRef}
                viewBox={`0 0 ${W} ${H}`}
                onMouseMove={handleMouseMove}
                onMouseLeave={() => setTooltip(null)}
                style={{ width: '100%', height: 'auto', cursor: 'crosshair' }}
              >
                {/* Grid + Y ekseni */}
                {yTicks.map(v => {
                  const y = PAD.top + (1 - v) * INNER_H
                  return (
                    <g key={v}>
                      <line x1={PAD.left} y1={y} x2={PAD.left + INNER_W} y2={y}
                        stroke="rgba(255,255,255,0.07)" strokeWidth="1" />
                      <text x={PAD.left - 8} y={y + 4} textAnchor="end"
                        fill="rgba(255,255,255,0.45)" fontSize="11">
                        {Math.round(v * 100)}%
                      </text>
                    </g>
                  )
                })}

                {/* X ekseni tick'leri */}
                {xTicks.map(t => {
                  const x = PAD.left + ((t - minT) / (maxT - minT)) * INNER_W
                  return (
                    <g key={t}>
                      <line x1={x} y1={PAD.top} x2={x} y2={PAD.top + INNER_H}
                        stroke="rgba(255,255,255,0.07)" strokeWidth="1" />
                      <text x={x} y={PAD.top + INNER_H + 16} textAnchor="middle"
                        fill="rgba(255,255,255,0.45)" fontSize="11">
                        {formatHour(t)}
                      </text>
                    </g>
                  )
                })}

                {/* Ekseni çerçevele */}
                <rect x={PAD.left} y={PAD.top} width={INNER_W} height={INNER_H}
                  fill="none" stroke="rgba(255,255,255,0.12)" strokeWidth="1" />

                {/* Tahmin çizgisi */}
                {predicted.length > 1 && (
                  <polyline
                    points={toPoints(predicted, minT, maxT)}
                    fill="none" stroke="#fb923c" strokeWidth="2"
                    strokeDasharray="6 3" strokeLinejoin="round"
                  />
                )}

                {/* Gerçek çizgisi */}
                {actual.length > 1 && (
                  <polyline
                    points={toPoints(actual, minT, maxT)}
                    fill="none" stroke="#60a5fa" strokeWidth="2.5"
                    strokeLinejoin="round"
                  />
                )}

                {/* Tooltip dikey çizgi */}
                {tooltip && (
                  <line x1={tooltip.x} y1={PAD.top} x2={tooltip.x} y2={PAD.top + INNER_H}
                    stroke="rgba(255,255,255,0.3)" strokeWidth="1" strokeDasharray="4 2" />
                )}
              </svg>

              {/* Tooltip kutusu */}
              {tooltip && (tooltip.a || tooltip.pr) && (
                <div className="chart-tooltip" style={{
                  left: `${(tooltip.x / W) * 100}%`,
                }}>
                  {tooltip.a && (
                    <div>
                      <span className="tt-label" style={{ color: '#60a5fa' }}>Gerçek</span>
                      <span>{formatFull(tooltip.a.time)}</span>
                      <span className="tt-val">{densityText(tooltip.a.density)}</span>
                    </div>
                  )}
                  {tooltip.pr && (
                    <div>
                      <span className="tt-label" style={{ color: '#fb923c' }}>Tahmin</span>
                      <span>{formatFull(tooltip.pr.time)}</span>
                      <span className="tt-val">{densityText(tooltip.pr.density)}</span>
                    </div>
                  )}
                </div>
              )}
            </div>

            {/* Özet istatistikler */}
            {actual.length > 0 && predicted.length > 0 && (
              <div className="comparison-stats">
                <StatCard label="Gerçek Ort." value={`${Math.round(avg(actual) * 100)}%`} color="#60a5fa" />
                <StatCard label="Tahmin Ort." value={`${Math.round(avg(predicted) * 100)}%`} color="#fb923c" />
                <StatCard label="Ortalama Hata" value={`±${Math.round(mae(actual, predicted) * 100)}%`} color="#a78bfa" />
                <StatCard label="Gerçek Veri" value={`${actual.length} ölçüm`} color="rgba(255,255,255,0.5)" />
              </div>
            )}

            {actual.length === 0 && (
              <div className="comparison-status">
                Gerçek trafik verisi henüz yok. Segment toplayıcısı çalışırken veriler birikecek.
              </div>
            )}
            {predicted.length === 0 && (
              <div className="comparison-status">
                Bu zaman aralığında tahmin kaydı bulunamadı.
              </div>
            )}
          </>
        )}
      </div>
    </div>
  )
}

function StatCard({ label, value, color }) {
  return (
    <div className="stat-card">
      <span className="stat-label">{label}</span>
      <span className="stat-value" style={{ color }}>{value}</span>
    </div>
  )
}

function avg(arr) {
  if (!arr.length) return 0
  return arr.reduce((s, p) => s + p.density, 0) / arr.length
}

function mae(actual, predicted) {
  if (!actual.length || !predicted.length) return 0
  // Her gerçek noktaya en yakın tahmini eşleştir
  const pairs = actual.map(a => {
    const aT = new Date(a.time).getTime()
    const closest = predicted.reduce((best, p) => {
      const d = Math.abs(new Date(p.time).getTime() - aT)
      return d < best.d ? { p, d } : best
    }, { p: null, d: Infinity })
    return closest.p ? Math.abs(a.density - closest.p.density) : null
  }).filter(v => v !== null)
  if (!pairs.length) return 0
  return pairs.reduce((s, v) => s + v, 0) / pairs.length
}
