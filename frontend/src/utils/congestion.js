// TKM yoğunluk sınıfı → etiket ve renk. Canlı harita, tahmin ufukları, lokasyon tahminleri ve karşılaştırma sayfası
// yalnız buradan okur. Etiketler ve renkler İBB canlı haritasının eşlemesi: uym.ibb.gov.tr/yharita6,
// assets/js/app.fbfecb71.js (2026-12-21'de okundu); docs/PLAN_OTONOM_CALISMA.md Faz 6b2 raporu.
// ink: çip yazısının rengi. Etiket metni sınıf rengiyle yazılmaz: koyu temada 5, açık temada 1 ve 3 zeminde
// okunmuyordu (kontrast < 2,5); etiket sınıf renginde bir çiptir.
export const CONGESTION_CLASSES = [
  { cls: 1, label: 'Serbest', color: '#77b791', ink: '#0f172a' },
  { cls: 2, label: 'Açık', color: '#4d8463', ink: '#ffffff' },
  { cls: 3, label: 'Akıcı', color: '#f9a346', ink: '#0f172a' },
  { cls: 4, label: 'Yoğun', color: '#d85050', ink: '#0f172a' },
  { cls: 5, label: 'Çok Yoğun', color: '#842320', ink: '#ffffff' },
]

// Koyu yol (~#474853) ve açık zemin (~#fcf9f5) üstünde ~3:1; eski #475569 koyu yolda görünmüyordu
export const NO_DATA = { cls: null, label: 'Veri yok', color: '#8b93a1', ink: '#0f172a' }

// Koyu ve uydu zeminde bordo 5 yolun rengiyle aynı parlaklıkta (kontrast 1,03): İBB'nin thin_line() outline'ı gibi
// altına açık kontur çizilir
export const DARK_CASED_CLASSES = new Set([5])
export const CASING_COLOR = '#ffe4e1'
export const CASING_EXTRA_WEIGHT = 3

const BY_CLASS = new Map(CONGESTION_CLASSES.map(c => [c.cls, c]))
const BAR_FULL_CLASS = 5

export function congestionInfo(cls) {
  return BY_CLASS.get(cls) ?? NO_DATA
}

export const congestionColor = cls => congestionInfo(cls).color
export const congestionLabel = cls => congestionInfo(cls).label
export const congestionBarPct = cls => (BY_CLASS.has(cls) ? Math.min(1, cls / BAR_FULL_CLASS) * 100 : 0)

export function congestionChipStyle(cls) {
  const c = congestionInfo(cls)
  return { background: c.color, color: c.ink, borderRadius: 4, padding: '1px 6px', fontWeight: 600 }
}

// Leaflet popup'ları HTML dizesi; etiketler sabit metin
export function congestionChipHtml(cls) {
  const c = congestionInfo(cls)
  return `<span style="background:${c.color};color:${c.ink};border-radius:4px;padding:1px 6px;font-weight:600;font-size:0.78rem">${c.label}</span>`
}

// Hız / serbest akış oranı → sınıf; sınıf > k ⇔ oran < RATIO_BOUNDS[k - 1]. Bin deposundan (2026-11-23 → 12-20,
// 32,45 M 15 dk satır, 14.299 segment; oran = hız / segment p90) her k için doğruluğu en yüksek tek global kesim
// (Faz 6b2 raporu). Sınıf tablosundaki 0,15 / 0,30 / 0,60 bantları gösterim aralığıydı, sınır değil.
export const RATIO_BOUNDS = [0.96, 0.84, 0.365, 0.2]

export function ratioClass(ratio) {
  if (ratio == null || !Number.isFinite(ratio)) return null
  const k = RATIO_BOUNDS.findIndex(bound => ratio >= bound)
  return k === -1 ? RATIO_BOUNDS.length + 1 : k + 1
}

// prediction_service.MAX_SPEED: density_index = 1 − hız / 120
export const LOCATION_MAX_SPEED_KMH = 120

export const locationSpeed = density =>
  density == null || !Number.isFinite(density) ? null : (1 - density) * LOCATION_MAX_SPEED_KMH

// Serbest akışı olmayan lokasyonun eski davranışı (yoğunluk endeksi eşikleri, 5'e çıkmaz)
function legacyDensityClass(density) {
  if (density < 0.25) return 1
  if (density < 0.5) return 2
  if (density < 0.75) return 3
  return 4
}

// Lokasyon tahmini (density_index) → TKM sınıfı; freeFlowKmh /locations'ın free_flow_kmh'ı
export function locationClass(density, freeFlowKmh) {
  if (density == null || !Number.isFinite(density)) return null
  if (!(freeFlowKmh > 0)) return legacyDensityClass(density)
  return ratioClass(locationSpeed(density) / freeFlowKmh)
}
