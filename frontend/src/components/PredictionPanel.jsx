/* eslint-disable react/prop-types */
import { congestionChipStyle, congestionColor, congestionLabel, locationClass, locationSpeed } from '../utils/congestion'

function formatTime(iso) {
  return new Date(iso).toLocaleString('tr-TR', {
    timeZone: 'Europe/Istanbul',
    month: 'short', day: 'numeric',
    hour: '2-digit', minute: '2-digit',
  })
}

export default function PredictionPanel({ result, locationName, freeFlowKmh, onClose }) {
  const { density_index: d, predicted_speed, target_time, model_name, confidence, cached, horizon_hours } = result
  const cls = locationClass(d, freeFlowKmh)
  const color = congestionColor(cls)
  const speed = (predicted_speed ?? locationSpeed(d)).toFixed(0)

  return (
    <div className="side-panel">
      <div className="panel-header">
        <div>
          <div className="panel-title">{locationName}</div>
          <div className="panel-sub">{horizon_hours} saat sonraki tahmin</div>
        </div>
        <button className="modal-close" onClick={onClose}>✕</button>
      </div>

      {/* Yoğunluk göstergesi */}
      <div className="density-ring-wrap">
        <svg viewBox="0 0 100 100" className="density-ring">
          <circle cx="50" cy="50" r="40" fill="none" stroke="var(--ring-track)" strokeWidth="10" />
          <circle
            cx="50" cy="50" r="40" fill="none"
            stroke={color} strokeWidth="10"
            strokeDasharray={`${d * 251.2} 251.2`}
            strokeLinecap="round"
            transform="rotate(-90 50 50)"
          />
        </svg>
        <div className="density-ring-label">
          <div className="density-pct">{(d * 100).toFixed(1)}%</div>
          <div className="density-text"><span style={congestionChipStyle(cls)}>{congestionLabel(cls)}</span></div>
        </div>
      </div>

      {/* Metrikler */}
      <div className="metrics">
        <div className="metric">
          <span className="metric-label">Tahmini hız</span>
          <span className="metric-value">~{speed} km/h</span>
        </div>
        <div className="metric">
          <span className="metric-label">Hedef zaman</span>
          <span className="metric-value">{formatTime(target_time)}</span>
        </div>
        <div className="metric">
          <span className="metric-label">Model</span>
          <span className="metric-value">{model_name}</span>
        </div>
        <div className="metric">
          <span className="metric-label">Güven</span>
          <span className="metric-value">%{(confidence * 100).toFixed(0)}</span>
        </div>
      </div>

      {cached && (
        <div className="cached-tag" style={{ margin: '0 20px' }}>⚡ Redis cache&apos;den</div>
      )}
    </div>
  )
}
