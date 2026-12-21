// TKM yoğunluk sınıfı → etiket ve renk. Canlı harita, tahmin ufukları ve karşılaştırma sayfası yalnız buradan okur.
export const CONGESTION_CLASSES = [
  { cls: 1, label: 'Açık', color: '#22c55e' },
  { cls: 2, label: 'Akıcı', color: '#a3e635' },
  { cls: 3, label: 'Yoğun', color: '#f97316' },
  { cls: 4, label: 'Çok Yoğun', color: '#dc2626' },
  // TKM 5'i de döndürür; etiketi sınıf anlamı kararını bekliyor (docs/PLAN_OTONOM_CALISMA.md, Faz 6b raporu)
  { cls: 5, label: '5', color: '#dc2626' },
]

export const NO_DATA = { cls: null, label: 'Veri yok', color: '#475569' }

const BY_CLASS = new Map(CONGESTION_CLASSES.map(c => [c.cls, c]))
const BAR_FULL_CLASS = 4

export function congestionInfo(cls) {
  return BY_CLASS.get(cls) ?? NO_DATA
}

export const congestionColor = cls => congestionInfo(cls).color
export const congestionLabel = cls => congestionInfo(cls).label
export const congestionBarPct = cls => (BY_CLASS.has(cls) ? Math.min(1, cls / BAR_FULL_CLASS) * 100 : 0)

// Lokasyon tahminlerinin yoğunluk endeksi (0–1) aynı sınıf ölçeğine çevrilir
export function densityClass(density) {
  if (density == null || !Number.isFinite(density)) return null
  if (density < 0.25) return 1
  if (density < 0.5) return 2
  if (density < 0.75) return 3
  return 4
}

export const densityColor = density => congestionColor(densityClass(density))
export const densityLabel = density => congestionLabel(densityClass(density))
