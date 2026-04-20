# Veri Akışı — Istanbul Traffic Prediction System

## 1. Genel Sistem Mimarisi

```
┌─────────────────────────────────────────────────────────────────┐
│                        DIŞ DÜNYA                                │
│                                                                  │
│   📱 Client (Browser/App)    🌤️ Open-Meteo API (Hava Durumu)   │
└──────────┬──────────────────────────────┬───────────────────────┘
           │ HTTP Request                  │ HTTP (Ücretsiz)
           ▼                              ▼
┌─────────────────────────┐   ┌──────────────────────────────┐
│   FastAPI (port 8000)   │   │   WeatherCollector           │
│   src/api/main.py       │   │   (Open-Meteo istemcisi)     │
└──────────┬──────────────┘   └──────────────────────────────┘
           │                              ▲
           │                              │ ARQ Worker çağırır
           ▼                              │
┌─────────────────────────┐   ┌──────────────────────────────┐
│   PredictionService     │◄──│   ARQ Worker (arka plan)     │
│   (Tahmin Orkestratörü) │   │   Her saat + Günde 4x        │
└──────────┬──────────────┘   └──────────────────────────────┘
           │
    ┌──────┼──────────────┐
    ▼      ▼              ▼
┌───────┐ ┌──────┐ ┌──────────────┐
│ Redis │ │  DB  │ │  ML Model    │
│ Cache │ │(Tim- │ │  (LightGBM)  │
│ 5 dk  │ │scale)│ │  RMSE=8.02   │
└───────┘ └──────┘ └──────────────┘
```

---

## 2. API Request Akışı (Cache → DB → Üret)

```
Client: GET /api/v1/predictions/FSM_AVRUPA
              │
              ▼
   ┌─────────────────────┐
   │  predictions.py     │
   │  Route Handler      │
   └──────────┬──────────┘
              │
              ▼
   ┌──────────────────────────────────────┐
   │  for h in [1,2,3,6,12,24]:          │
   │                                      │
   │  key = "prediction:FSM_AVRUPA:{h}h"  │
   │                                      │
   │       Redis'te var mı?               │
   └──────────────┬───────────────────────┘
                  │
        ┌─────────┴──────────┐
       EVET                  HAYIR
        │                    │
        ▼                    ▼
   ┌─────────┐    ┌──────────────────────────┐
   │ Cache'den│    │ missing_horizons listesine│
   │ döndür  │    │ ekle                      │
   │cached:true│   └────────────┬─────────────┘
   └─────────┘                 │
                               ▼
                  ┌────────────────────────┐
                  │  PredictionService     │
                  │  .generate_predictions │
                  │  _for_location()       │
                  └────────────────────────┘
                               │
                               ▼
                  ┌────────────────────────┐
                  │  1. DB'den son 168     │
                  │     saatlik hız verisi │
                  │     traffic_measurements│
                  └────────────────────────┘
                               │
                               ▼
                  ┌────────────────────────┐
                  │  2. Open-Meteo'dan     │
                  │     hava durumu çek    │
                  │     (max_horizon saat) │
                  └────────────────────────┘
                               │
                               ▼
                  ┌────────────────────────┐
                  │  3. Recursive Forecast │
                  │     (aşağıda detay)    │
                  └────────────────────────┘
                               │
                       ┌───────┴───────┐
                       ▼               ▼
              ┌──────────────┐  ┌──────────────┐
              │  DB'ye kaydet│  │ Redis'e yaz  │
              │  predictions │  │ TTL = 5 dk   │
              └──────────────┘  └──────────────┘
                               │
                               ▼
                    JSON Response → Client
```

---

## 3. Recursive Multi-Horizon Forecasting (Kalp)

```
Girdi: y_history = Son 168 saatlik hız serisi (DB'den)
       horizons  = [1, 2, 3, 6, 12, 24]

step=1 ──────────────────────────────────────────────────────────
  target_time = şimdi + 1h

  Özellikler:
  ┌─────────────────────────────────────────────────────────┐
  │ Cyclical  │ hour_sin, hour_cos, dow_sin/cos, month_sin/cos│
  │ Lag       │ lag_1=y[t-1], lag_2, lag_3, lag_24, lag_48,  │
  │           │ lag_168 (GERÇEK geçmiş veriden)               │
  │ Rolling   │ roll24, roll168                               │
  │ Hava      │ RAIN_MM=0.0, SNOWFALL_CM=0.0 (forecast'tan)  │
  │ Tatil     │ TATIL=0                                       │
  └─────────────────────────────────────────────────────────┘
                         │
                         ▼
              ┌──────────────────┐
              │  LightGBM Model  │──► pred_1h = 72.4 km/h
              └──────────────────┘
                         │
                         ▼
         y_rec[t+1] = 72.4  ◄── Seriye geri beslenir!

step=2 ──────────────────────────────────────────────────────────
  target_time = şimdi + 2h

  Lag'lar:
  ┌────────────────────────────────────────────┐
  │ lag_1 = y_rec[t+1] = 72.4  ← TAHMİN!      │
  │ lag_2 = y_history[t]       ← GERÇEK VERİ  │
  │ lag_3 = y_history[t-1]     ← GERÇEK VERİ  │
  └────────────────────────────────────────────┘
                         │
                         ▼
              ┌──────────────────┐
              │  LightGBM Model  │──► pred_2h = 68.1 km/h
              └──────────────────┘
                         │
                         ▼
         y_rec[t+2] = 68.1

...step 3, 4, 5... (kaydedilmez, sadece lag için kullanılır)

step=6 ──────────────────────────────────────────────────────────
  lag_1 = y_rec[t+5]  ← 5 adım önceki TAHMİN
  lag_2 = y_rec[t+4]
  ...
  lag_24 = y_history[t-18] ← Hâlâ GERÇEK VERİ
                         │
                         ▼
              ┌──────────────────┐
              │  LightGBM Model  │──► pred_6h = 55.3 km/h
              └──────────────────┘

... 12h, 24h aynı şekilde devam eder ...

Sonuç:
  density_index = 1 - (speed / 120.0)
  pred_1h  → speed=72.4 → density=0.40 (orta yoğunluk)
  pred_6h  → speed=55.3 → density=0.54 (yüksek yoğunluk)
  pred_24h → speed=??   → density=??
```

---

## 4. ARQ Worker Zamanlaması (Arka Plan)

```
Saat Çizelgesi:
                00:00  01:00  02:00  ... 06:00  ... 12:00  ... 18:00
                  │      │      │          │          │          │
generate_         ●      ●      ●    ...   ●    ...   ●    ...   ●
predictions       │      │      │          │          │          │
(Her saat 00'da)  │                                              │
                  │                                              │
collect_          ●                         ●          ●         ●
weather           │                         │          │         │
(00:30, 06:30,    ▼
12:30, 18:30)  ┌────────────────────────────────────┐
               │  ARQ → Redis Queue'ya task koy      │
               │  Worker Redis'i dinler → çalıştırır │
               └────────────────────────────────────┘
```

---

## 5. Dependency Injection Zinciri

```
HTTP Request gelir
       │
       ▼
dependencies.py ─── FastAPI Depends() zinciri:
       │
       ├── get_db() ──────────────────► AsyncSession (SQLAlchemy)
       │       │
       │       ├── get_traffic_repository()  ──► TrafficRepository
       │       ├── get_weather_repository()  ──► WeatherRepository
       │       └── get_prediction_repository()► PredictionRepository
       │
       ├── get_weather_client() ─────► OpenMeteoWeatherClient
       │
       ├── get_traffic_model() ──────► LightGBM (disk'ten 1x yüklenir)
       │                                         ↑
       │                               _cached_model (module-level)
       │
       ├── get_feature_engineer() ───► TrafficFeatureEngineer
       │                                         ↑
       │                               _cached_feature_engineer
       │
       └── get_cache_manager() ──────► CacheManager (Redis)
                    │
                    ▼
         get_prediction_service()
                    │
                    ▼
          PredictionService(tüm bağımlılıklar inject edildi)
```

---

## 6. Veri Katmanları & Tablolar

```
CSV Dosyası                    TimescaleDB
(7714 satır)
                               ┌─────────────────────────┐
TARIH, ZAMAN,     seed_data.py │  traffic_locations      │
GIDISHIZ,        ────────────► │  id, code, name,        │
GIDENARACSAYISI                │  lat, lon, type         │
RAIN_MM,                       │  (2 kayıt mevcut)       │
SNOWFALL_CM,                   └─────────────────────────┘
DAY_OF_WEEK,
TATIL             seed_data.py ┌─────────────────────────┐
                 ────────────► │  traffic_measurements   │ ← HyperTable
                               │  time, location_id,     │   (TimescaleDB)
                               │  average_speed,         │
                               │  vehicle_count          │
                               │  (7714 kayıt)           │
                               └─────────────────────────┘

Open-Meteo API   worker/service┌─────────────────────────┐
                 ────────────► │  weather_data           │ ← HyperTable
                               │  time, location_id,     │
                               │  precipitation,         │
                               │  snowfall, temperature  │
                               └─────────────────────────┘

PredictionService────────────► ┌─────────────────────────┐
                               │  predictions            │
                               │  time, location_id,     │
                               │  horizon_hours,         │
                               │  predicted_speed,       │
                               │  density_index=0.0-1.0  │
                               └─────────────────────────┘
```

---

## 7. Bir Tahmin İsteğinin Zaman Çizelgesi

```
1ms    → Redis kontrol (cache hit → anında döner)
  │
  └── Cache miss → devam:
        │
50ms   → DB'den 168h trafik geçmişi çek (lag için)
        │
200ms  → Open-Meteo'dan hava tahmini çek (24h)
        │
10ms   → Feature engineering (sin/cos, lag, rolling)
        │
5ms    → LightGBM predict × 24 adım (recursive)
        │
10ms   → DB'ye predictions tablosuna yaz
        │
1ms    → Redis'e 5dk TTL ile yaz
        │
        → JSON Response (density_index, predicted_speed, horizon)
```

---

## Kritik Notlar

- **Recursive hata birikimi**: Horizon arttıkça lag'lar gerçek veri yerine tahmin kullanır, belirsizlik artar (1h > 24h doğruluğu).
- **Ara adımlar**: 1-24 arası her step hesaplanır ama yalnızca `[1,2,3,6,12,24]` DB/Redis'e kaydedilir.
- **Model cache**: `_cached_model` ve `_cached_feature_engineer` process ömrü boyunca bellekte tutulur, her request'te diskten okunmaz.
- **density_index**: `1 - (speed / 120.0)` formülüyle hesaplanır. 0 = boş yol, 1 = tam tıkanıklık.
