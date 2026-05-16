/* eslint-disable react/prop-types */
import { useState } from 'react'

export default function PredictionModal({ locations, preselect, onSubmit, onClose }) {
  const [location, setLocation] = useState(preselect || locations[0]?.code || '')
  const [hourInput, setHourInput] = useState('1')

  const hour = parseInt(hourInput, 10)
  const isValidHour = !isNaN(hour) && hour >= 1 && hour <= 24

  function handleSubmit() {
    if (!location || !isValidHour) return
    onSubmit({ location, horizon: hour })
  }

  return (
    <div className="modal-overlay" onClick={e => e.target === e.currentTarget && onClose()}>
      <div className="modal">
        <div className="modal-header">
          <span>Tahmin Oluştur</span>
          <button className="modal-close" onClick={onClose}>✕</button>
        </div>

        <div className="modal-section">
          <div className="modal-label">Lokasyon</div>
          <div className="pill-group">
            {locations.map(l => (
              <button
                key={l.code}
                className={`pill${location === l.code ? ' active' : ''}`}
                onClick={() => setLocation(l.code)}
              >
                {l.code.replace('_', ' ')}
              </button>
            ))}
          </div>
        </div>

        <div className="modal-section">
          <div className="modal-label">Kaç saat sonrası? (1 – 24)</div>
          <div style={{ display: 'flex', alignItems: 'center', gap: 12 }}>
            <input
              type="number"
              min={1}
              max={24}
              value={hourInput}
              onChange={e => setHourInput(e.target.value)}
              className="hour-input"
            />
            {!isValidHour && hourInput !== '' && (
              <span className="form-hint error">1-24 arası girin</span>
            )}
          </div>
        </div>

        <div className="modal-actions">
          <button className="btn-ghost" onClick={onClose}>İptal</button>
          <button className="btn-primary" onClick={handleSubmit} disabled={!location || !isValidHour}>
            Tahmin Oluştur
          </button>
        </div>
      </div>
    </div>
  )
}
