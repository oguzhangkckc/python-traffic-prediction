/* eslint-disable react/prop-types */
import { useMemo, useState } from 'react'

const DONUS_SUFFIX = '_DONUS'

function buildGroups(locations) {
  const map = new Map()
  for (const loc of locations) {
    const isDonus = loc.code.endsWith(DONUS_SUFFIX)
    const baseCode = isDonus ? loc.code.slice(0, -DONUS_SUFFIX.length) : loc.code
    if (!map.has(baseCode)) {
      map.set(baseCode, { baseCode, baseName: baseCode, gidisCode: null, donusCode: null })
    }
    const entry = map.get(baseCode)
    if (isDonus) {
      entry.donusCode = loc.code
      if (!entry.baseName || entry.baseName === baseCode) {
        entry.baseName = loc.name?.replace(/\s*-\s*Dönüş$/i, '') || baseCode
      }
    } else {
      entry.gidisCode = loc.code
      entry.baseName = loc.name?.replace(/\s*-\s*Gidiş$/i, '') || baseCode
    }
  }
  return Array.from(map.values())
}

export default function PredictionModal({ locations, preselect, onSubmit, onClose }) {
  const groups = useMemo(() => buildGroups(locations), [locations])

  const preselectGroup = useMemo(() => {
    if (!preselect) return null
    const base = preselect.endsWith(DONUS_SUFFIX) ? preselect.slice(0, -DONUS_SUFFIX.length) : preselect
    return groups.find(g => g.baseCode === base) || null
  }, [groups, preselect])

  const [selectedGroup, setSelectedGroup] = useState(preselectGroup)
  const [direction, setDirection] = useState(() => {
    if (!preselect || !preselectGroup) return null
    return preselect.endsWith(DONUS_SUFFIX) ? 'donus' : 'gidis'
  })
  const [hourInput, setHourInput] = useState('1')

  const hour = parseInt(hourInput, 10)
  const isValidHour = !isNaN(hour) && hour >= 1 && hour <= 24

  const selectedCode = selectedGroup
    ? (direction === 'donus' ? selectedGroup.donusCode : direction === 'gidis' ? selectedGroup.gidisCode : null)
    : null

  const canSubmit = isValidHour && (
    !selectedGroup || (selectedGroup && selectedCode)
  )

  const submitLabel = !selectedGroup
    ? 'Tüm Lokasyonlar İçin Tahmin Oluştur'
    : 'Tahmin Oluştur'

  function handleSelectGroup(group) {
    if (selectedGroup?.baseCode === group.baseCode) {
      // Aynı gruba tekrar tıklayınca seçimi kaldır → "tümü" moduna döner
      setSelectedGroup(null)
      setDirection(null)
      return
    }
    setSelectedGroup(group)
    // Tek yön varsa otomatik seç
    if (group.gidisCode && !group.donusCode) setDirection('gidis')
    else if (group.donusCode && !group.gidisCode) setDirection('donus')
    else setDirection(null)
  }

  function handleSubmit() {
    if (!canSubmit) return
    onSubmit({ location: selectedCode, horizon: hour })
  }

  return (
    <div className="modal-overlay" onClick={e => e.target === e.currentTarget && onClose()}>
      <div className="modal">
        <div className="modal-header">
          <span>Tahmin Oluştur</span>
          <button className="modal-close" onClick={onClose}>✕</button>
        </div>

        <div className="modal-section">
          <div className="modal-label">Lokasyon (seçmezsen tümü için üretilir)</div>
          <div className="pill-group">
            {groups.map(g => (
              <button
                key={g.baseCode}
                className={`pill${selectedGroup?.baseCode === g.baseCode ? ' active' : ''}`}
                onClick={() => handleSelectGroup(g)}
                title={g.baseName}
              >
                {g.baseName}
              </button>
            ))}
          </div>
        </div>

        {selectedGroup && (
          <div className="modal-section">
            <div className="modal-label">Yön</div>
            <div className="pill-group">
              {selectedGroup.gidisCode && (
                <button
                  className={`pill${direction === 'gidis' ? ' active' : ''}`}
                  onClick={() => setDirection('gidis')}
                >
                  Gidiş
                </button>
              )}
              {selectedGroup.donusCode && (
                <button
                  className={`pill${direction === 'donus' ? ' active' : ''}`}
                  onClick={() => setDirection('donus')}
                >
                  Dönüş
                </button>
              )}
            </div>
            {!direction && (
              <div className="form-hint" style={{ marginTop: 6 }}>Yön seçin</div>
            )}
          </div>
        )}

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
          <button className="btn-primary" onClick={handleSubmit} disabled={!canSubmit}>
            {submitLabel}
          </button>
        </div>
      </div>
    </div>
  )
}
