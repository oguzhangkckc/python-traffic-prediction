# FSM Avrupa Girişi — Trafik Tahmini Uçtan Uca Süreç Dokümanı

Bu doküman, **FSM Köprüsü Avrupa Girişi** (`location_code = FSM_AVRUPA`) noktası için ham veri temizlemeden başlayıp model eğitimi ve canlı çok-ufuklu (multi-horizon) tahmin üretimine kadar olan tüm pipeline'ı sırasıyla anlatır. Her adımda hangi dosyaların / fonksiyonların devreye girdiği, hangi feature'ların üretildiği ve sonuçların nereye (DB / Cache / API) yazıldığı detaylandırılmıştır.

---

## 0. Genel Akış (Bird's-eye view)

```
┌─────────────────────┐    ┌─────────────────────┐    ┌──────────────────────┐
│ 1. CSV Hazırlama    │ → │ 2. Seed (TimescaleDB)│ → │ 3. Feature Engineering│
│ (notebook + 7 CSV)  │    │ src/scripts/seed_*  │    │ TrafficFeatureEngineer│
└─────────────────────┘    └─────────────────────┘    └──────────┬───────────┘
                                                                  │
┌─────────────────────┐    ┌─────────────────────┐    ┌──────────▼───────────┐
│ 6. API + Cache      │ ← │ 5. ARQ Cron (saatlik)│ ← │ 4. Model Eğitimi     │
│ /api/v1/predictions │    │ generate_predictions │    │ scripts/train_model  │
└─────────────────────┘    └─────────────────────┘    └──────────────────────┘
```

- **Hedef değişken (target):** `GIDISHIZ` — saatlik ortalama hız (km/h).
- **Lokasyon:** `FSM_AVRUPA` (id=1) — DEDEKTOR id = 90, lat=41.0879, lon=29.0544.
- **Tahmin ufukları (horizons):** 1h, 2h, 3h, 6h, 12h, 24h ileri.
- **En iyi model:** LightGBM (RMSE ≈ 8.02, R² ≈ 0.928 — `GIDENARACSAYISI` feature'ı ile).

---

## 1. Veri Temizleme & Birleştirme (Notebook Pipeline)

Tüm preprocessing adımları [datasets_for_preprocessing/fsm_avrupa_girisi_data_preprocessing.ipynb](datasets_for_preprocessing/fsm_avrupa_girisi_data_preprocessing.ipynb) içinde yer alır. Notebook, ham IBB verisini 7 ardışık CSV'ye dönüştürür:

| # | Dosya | Açıklama | Satır |
|---|-------|----------|-------|
| 01 | `01_fsm_veritalebi.csv` | Ham IBB veri talebi (tüm dedektörler) | 46.003 |
| 02 | `02_fsm_veritalebi_selected.csv` | İhtiyaç dışı kolonlar atıldı | 46.003 |
| 03 | `03_fsm_veritalebi_giden.csv` | `GUAT + GKAT → GIDENARACSAYISI` türetildi | 46.003 |
| 04 | `04_fsm_avrupa_girisi.csv` | `DEDEKTORADI == "FSM Avrupa Girişi"` filtresi | 7.714 |
| 05 | `05_fsm_avrupa_girisi_weather.csv` | Open-Meteo Archive ile saatlik yağmur/kar eklendi | 7.714 |
| 06 | `06_fsm_avrupa_girisi_weather_dow.csv` | Haftanın günü (`DAY_OF_WEEK_NUMBER`, `DAY_OF_WEEK`) eklendi | 7.714 |
| 07 | `07_fsm_avrupa_girisi_weather_dow_tatil.csv` | Resmi + dini bayram + arife → `TATİL` kolonu eklendi | 7.714 |

### Adım 1.1 — Kolon seçimi
- Girdi: `01_fsm_veritalebi.csv` (kolonlar: `TARİH, DEDEKTOR, DEDEKTORADI, ZAMAN, GUAT, DUAT, GKAT, DKAT, GIDISHIZ, DONUSHIZ`).
- Tutulan kolonlar: `tarih, dedektor, dedektoradı, zaman, guat, gkat, gidishiz`.
- Çıktı: `02_fsm_veritalebi_selected.csv`.

### Adım 1.2 — Araç sayısı türetme
- `GIDENARACSAYISI = GUAT + GKAT` (boş değerler 0 ile doldurulur, `GUAT/GKAT` drop edilir).
- Çıktı: `03_fsm_veritalebi_giden.csv`.

### Adım 1.3 — FSM Avrupa Girişi filtresi
- `DEDEKTORADI.str.strip() == "FSM Avrupa Girişi"` ile sadece tek nokta tutulur.
- 46K → 7.7K satır.
- Çıktı: `04_fsm_avrupa_girisi.csv`.

### Adım 1.4 — Hava durumu eklenmesi (Open-Meteo Archive API)
- Koordinat: **LAT=41.091301, LON=29.062000**.
- Endpoint: `https://archive-api.open-meteo.com/v1/archive`.
- Saatlik değişkenler: `rain` (mm), `snowfall` (cm).
- Trafik tarafında `TARİH + ZAMAN` `datetime`'e parse edilip `dt.floor("h")` ile saatlik anahtar üretilir; hava DF'i ile **left join**.
- Çıktı: `fsm_weather.csv` + `05_fsm_avrupa_girisi_weather.csv`.

### Adım 1.5 — Haftanın günü
- `tarih.dt.dayofweek` (0=Pazartesi … 6=Pazar) → `DAY_OF_WEEK_NUMBER`.
- Türkçe karşılığı → `DAY_OF_WEEK` ("Pazartesi", "Salı", …).
- Çıktı: `06_fsm_avrupa_girisi_weather_dow.csv`.

### Adım 1.6 — Tatil takvimi
- `holidays.Turkey` paketinden resmi + dini bayramlar çekilir, dini bayramlar için **arife** günleri de eklenir.
- Çıktı: `tr_holidays_official_and_religious.csv` (kolonlar: `date, holiday_name, holiday_type`).
- Trafik veriye `TATİL` (0/1) flag'i bu setten join'lenir.
- Final çıktı: `07_fsm_avrupa_girisi_weather_dow_tatil.csv` (pipeline'ın altın kaynağı).

> **Final şema (07 CSV):** `TARİH, DEDEKTOR, DEDEKTORADI, ZAMAN, GIDISHIZ, GIDENARACSAYISI, RAIN_MM, SNOWFALL_CM, DAY_OF_WEEK_NUMBER, DAY_OF_WEEK, TATİL`.

---

## 2. Veritabanı Seed'leme

Script: [src/scripts/seed_data.py](src/scripts/seed_data.py)

```bash
python -m src.scripts.seed_data
# veya kuru çalıştırma:
python -m src.scripts.seed_data --csv-path datasets_for_preprocessing/07_fsm_avrupa_girisi_weather_dow_tatil.csv --dry-run
```

İşlem:
1. CSV okunur, `TARİH + ZAMAN` birleştirilip `datetime` üretilir.
2. Numerik kolonlar (`GIDISHIZ, GIDENARACSAYISI, RAIN_MM, SNOWFALL_CM, TATİL`) `pd.to_numeric(errors="coerce")` ile cast'lenir.
3. **`traffic_measurements`** hypertable'ına 500'lük batch'lerle `INSERT … ON CONFLICT DO NOTHING`:
   - `time`, `location_id=1`, `vehicle_count=GIDENARACSAYISI`, `average_speed=GIDISHIZ`, `direction='avrupa_to_anadolu'`, `source='csv_seed'`.
4. **`weather_data`** hypertable'ına yine batch'lerle:
   - `precipitation=RAIN_MM`, `snowfall=SNOWFALL_CM`, `is_forecast=False`.

> `traffic_locations` tablosu [docker/init.sql](docker/init.sql) içinde önceden seed'lenmiştir (`FSM_AVRUPA` id=1, `FSM_ANADOLU` id=2). Hypertable tanımları da bu dosyada (`create_hypertable('traffic_measurements','time')`, `create_hypertable('weather_data','time')`, `create_hypertable('predictions','created_at')`).

---

## 3. Feature Engineering

Sınıf: [TrafficFeatureEngineer](src/data/preprocessors/feature_engineer.py) — hem eğitim hem canlı tahmin sırasında **aynı feature setini** üretir. Bu garanti, train/serve skew'i engellemenin temelidir.

### 3.1 Hedef ve sabitler
- `TARGET = "GIDISHIZ"`
- `LAGS = [1, 2, 3, 24, 48, 168]` (saat)
- `ROLLING_WINDOWS = [24, 168]` (saatlik ortalamalar)
- `FEATURE_COLS` (19 kolon): cyclical zaman + lag + rolling + exojen.

### 3.2 `prepare_dataframe(df)` adımları
1. `datetime` kolonu yoksa `TARİH + ZAMAN`'dan üretilir, index olarak set edilir, kronolojik sıralanır.
2. Numerik cast (`GIDISHIZ, GIDENARACSAYISI, RAIN_MM, SNOWFALL_CM, TATİL`).
3. Eksik exojenler için **fallback'ler**:
   - `RAIN_MM` yoksa 0.0
   - `SNOWFALL_CM` yoksa 0.0
   - `TATİL` yoksa [holiday_calendar.is_holiday](src/data/preprocessors/holiday_calendar.py) ile satır satır hesaplanır.
4. **Seasonal mean** çıkarımı: `(hour, dow)` ikilisi için `GIDISHIZ` ortalamaları + global mean (state olarak persist edilir).
5. Eksik `GIDISHIZ` değerleri önce `interpolate(method="time")`, kalanlar seasonal mean ile doldurulur.
6. **Cyclical temporal features (sin/cos):**
   - `hour_sin/cos` (24 periyot)
   - `dow_sin/cos` (7)
   - `month_sin/cos` (12)
   - `day_sin/cos` (31)
7. **Lag features:** `GIDISHIZ_lag_{1,2,3,24,48,168}` = `GIDISHIZ.shift(lag)`.
8. **Rolling features:** `GIDISHIZ_roll24`, `GIDISHIZ_roll168` (ortalama, `min_periods=1`).

### 3.3 `prepare_training_data(df)`
- `prepare_dataframe` sonrası ilk `max(LAGS) = 168` satır düşürülür (NaN lag temizliği).
- `FEATURE_COLS` üzerinde `dropna`.
- Döner: `(X: DataFrame[7K~ × 19], y: Series[GIDISHIZ])`.

### 3.4 `make_prediction_row(ts, y_history, weather, holiday)`
Canlı/recursive tahmin sırasında **tek satırlık** feature üretmek için kullanılır:
- Verilen `ts` (target timestamp) için cyclical değerleri hesaplar.
- Lag'leri `y_history` (geçmiş GIDISHIZ değerleri, `datetime` index'li `Series`) üzerinden çeker; 1 saatlik toleransla en yakın değeri bulur, bulamazsa seasonal mean'e düşer.
- Rolling pencereleri `ts - k saat` zincirinden hesaplar.
- Weather sözlüğünü ve `TATİL` flag'ini ekler.
- Çıktı: `pd.DataFrame[1 × 19]` (FEATURE_COLS sıralı).

### 3.5 Feature engineer state'i
- `seasonal_mean`, `global_mean` `joblib.dump` ile `models_saved/<model>/<model>_<loc>_<ver>_features.joblib` dosyasına kaydedilir.
- Canlı inference'ta [dependencies.get_feature_engineer](src/api/dependencies.py#L101-L125) bu state'i yükler ve module-level cache'ler.

---

## 4. Model Eğitimi

Script: [src/scripts/train_model.py](src/scripts/train_model.py)

```bash
python -m src.scripts.train_model \
  --model lightgbm \
  --version 1.0.0 \
  --location FSM_AVRUPA \
  --csv-path datasets_for_preprocessing/07_fsm_avrupa_girisi_weather_dow_tatil.csv
```

### 4.1 Pipeline
1. CSV yüklenir (`encoding="utf-8-sig"`).
2. `TrafficFeatureEngineer().prepare_training_data(df)` → `X, y`.
3. `ModelFactory.create(model_name, version)` ile registry üzerinden model instance:
   - Registry: `lightgbm`, `xgboost`, `catboost`, `random_forest` → [src/models/model_factory.py](src/models/model_factory.py).
4. `model.train(X, y)`:
   - `train_test_split(test_size=0.2, shuffle=False)` — **zaman serisi olduğu için karıştırma kapalı**.
   - Model fit edilir, validation set üzerinde `RMSE / MAE / R²` hesaplanır.
5. Metrikler stdout'a basılır, model artefaktı `models_saved/<model>/<model>_<location>_<version>.<ext>` dosyasına kaydedilir.
6. Feature engineer state'i `..._features.joblib` olarak saklanır.
7. `register_model_in_db(...)`:
   - Aynı `(name, location)` için aktif kayıtlar `is_active = FALSE` yapılır.
   - `model_registry` tablosuna yeni satır eklenir / upsert edilir (`ON CONFLICT (name, version, location_id, horizon_hours) DO UPDATE`).

### 4.2 Model adaptörleri ve hiperparametreler

| Model | Dosya | Tip | Anahtar parametreler |
|-------|-------|-----|----------------------|
| LightGBM (default) | [src/models/lightgbm_model.py](src/models/lightgbm_model.py) | `.lgbm.joblib` | `n_estimators=1200, lr=0.03, max_depth=8, subsample=0.8, colsample_bytree=0.8, reg_lambda=1.0` |
| XGBoost | [src/models/xgboost_model.py](src/models/xgboost_model.py) | `.xgb.json` | Aynı tree-boosting hiperparametreleri |
| CatBoost | [src/models/catboost_model.py](src/models/catboost_model.py) | `.cbm` | `iterations=1000, depth=6, lr=0.03, early_stopping_rounds=50` |
| Random Forest | [src/models/random_forest_model.py](src/models/random_forest_model.py) | `.rf.joblib` | `n_estimators=200, max_depth=15, n_jobs=-1` |
| Ensemble | [src/models/ensemble_model.py](src/models/ensemble_model.py) | dizin | LightGBM 0.5 + XGBoost 0.3 + RF 0.2 (varsayılan eşit) |

Tüm modeller [ITrafficModel](src/core/interfaces/__init__.py) interface'ini implemente eder (`train, predict, save, load, get_metrics, name, version`) → **Strategy Pattern**. Bu sayede `PredictionService` modelden bağımsız çalışır.

### 4.3 Eğitim metrikleri (notebook karşılaştırmasından)
- LightGBM + `GIDENARACSAYISI`: **RMSE 8.02, R² 0.928** (en iyi).
- LightGBM (vehicle count yok): RMSE 8.41, R² 0.914.

> **Not:** Production'da kullanılan 19 feature varsayılan olarak `GIDENARACSAYISI`'nı içermez (çünkü canlı tahminde 1-24 saat sonrası için araç sayısı bilinmez). Notebook'taki 20-feature versiyon backtesting içindir.

---

## 5. Canlı Tahmin Üretimi

Servis: [PredictionService.generate_predictions_for_location](src/services/prediction_service.py#L61)

### 5.1 Tetikleyiciler
- **Cron (otomatik):** [ARQ UnifiedWorkerSettings](src/services/job_manager.py) içinde `generate_predictions` job'u her saat başı (`:00`) tetiklenir. Cron tanımı `cron(generate_predictions, hour=set(range(24)), minute=0)`.
- **Manuel (lazy):** API'ye `GET /api/v1/predictions/FSM_AVRUPA` çağrısı geldiğinde cache miss varsa servis senkron çağrılır → [predictions.get_predictions](src/api/v1/routes/predictions.py#L54).

### 5.2 Akış (FSM_AVRUPA için)
1. **Lokasyon çözümü:** `traffic_repo.get_location_by_code("FSM_AVRUPA")` → id=1, lat/lon getirilir.
2. **Geçmiş veri (`y_history`) toplama:** `now - 168h` … `now` aralığı için `traffic_repo.get_measurements(...)`. Sıralı `pd.Series[datetime → average_speed]` üretilir.
3. **Fallback zinciri (gerçek veri yoksa):**
   - **a)** `predictions` tablosundan aynı aralıkta tahmin (gap-fill) varsa onlar kullanılır.
   - **b)** Yoksa son `traffic_measurements` kaydı bulunup ondan geriye 168 saat çekilir (uyarı log'lanır).
   - **c)** Hiçbir veri yoksa `InsufficientDataError` fırlatılır → HTTP 409.
4. **Hava durumu forecast'i:** `OpenMeteoWeatherClient.fetch_forecast(lat, lon, hours_ahead=max(horizons))` → her `datetime → {RAIN_MM, SNOWFALL_CM}` map'i. Aynı zamanda `weather_data` tablosuna `is_forecast=True` ile yazılır. Hata olursa varsayılan 0 ile devam edilir.
5. **Recursive multi-horizon forecasting:** `step = 1 … max_horizon` (varsayılan 24) için:
   ```
   target_time = now + step h
   weather     = weather_forecasts.get(target_time, {})
   holiday     = is_holiday(target_time)
   X_row       = feature_engineer.make_prediction_row(target_time, y_rec, weather, holiday)
   y_pred      = model.predict(X_row)[0]  →  max(0, y_pred)
   y_rec[target_time] = y_pred   # ← BİR sonraki adımın lag feature'ı oluyor
   ```
   Sadece `horizons` kümesindeki adımlar (1, 2, 3, 6, 12, 24) çıktı olarak biriktirilir; diğer ara adımlar sadece recursive zincire feed olmak için hesaplanır.
6. **Density index türetme:** `density = clamp(1 - speed/120, 0, 1)` (sabit `MAX_SPEED = 120`).
7. **DB kaydı:** `PredictionRepository.save_predictions_bulk(predictions)` → `predictions` hypertable'ına bulk insert. Her kayıt: `target_time, horizon_hours, predicted_speed, density_index, confidence=0.85, model_name, model_version, features_used (JSONB)`.
8. **Cache güncelleme:** Her horizon için Redis `SETEX prediction:FSM_AVRUPA:{h}h … TTL=300s` (default), `value` Prediction dict + `location_code`.

### 5.3 Sonuç şeması (API çıktısı)
`GET /api/v1/predictions/FSM_AVRUPA` → `list[PredictionOut]`:
```json
[
  {
    "location_code": "FSM_AVRUPA",
    "horizon_hours": 1,
    "target_time": "2026-05-16T11:00:00+00:00",
    "density_index": 0.31,
    "predicted_count": null,
    "confidence": 0.85,
    "model_name": "lightgbm",
    "cached": false
  },
  ...
]
```

---

## 6. API Katmanı

Router: [src/api/v1/routes/predictions.py](src/api/v1/routes/predictions.py)

### 6.1 Endpoint'ler
| Method | Path | Açıklama |
|--------|------|----------|
| GET | `/api/v1/predictions/FSM_AVRUPA` | Tüm horizon'lar (1,2,3,6,12,24). Query `?horizon=6` ile filtre. |
| GET | `/api/v1/predictions/FSM_AVRUPA/{h}h` | Tek horizon (örn. `/6h`). |
| GET | `/api/v1/predictions/FSM_AVRUPA/comparison` | Son 24 saatte gerçek (segment_traffic'ten saatlik ortalama) vs 1h-tahmin karşılaştırması. |

### 6.2 Cache-First strateji
1. Her istenen horizon için `cache.get("prediction:FSM_AVRUPA:{h}h")` denenir.
2. Cache'de olmayanlar `missing_horizons` listesine eklenir.
3. `missing_horizons` boş değilse `PredictionService.generate_predictions_for_location(location_code, horizons=missing)` çağrılır.
4. Üretilenler doğrudan response'a katılır, sırasıyla 1h → 24h şeklinde sıralanır.

### 6.3 Hata kodları
- 404 → lokasyon bulunamadı veya horizon için tahmin yok.
- 409 → `InsufficientDataError`: henüz yeterli geçmiş yok.
- 422 → desteklenmeyen horizon (`{1,2,3,6,12,24}` dışı).
- 503 → `ModelNotTrainedError`: aktif model artefaktı yok.

### 6.4 Karşılaştırma (`/comparison`) detayı
- Lokasyon kodundan `_LOCATION_SEGMENT_MAP` üzerinden TKM segment id alınır (`FSM_AVRUPA → 472`).
- `segment_traffic` hypertable'ından saatlik ortalama hız (`AVG(speed_kmh)`) — sadece `:45-:15` aralığındaki örnekler kullanılarak — hesaplanır.
- `predictions` tablosundan 1h horizon'lar çekilip yan yana koyulur.

---

## 7. Job Scheduling

Bütün cron'lar merkezi olarak [src/services/job_manager.py](src/services/job_manager.py) içinde `JOB_REGISTRY` üzerinden tanımlı. Tek process'te çalıştırma:

```bash
arq src.services.job_manager.UnifiedWorkerSettings

# Job listesini görmek için:
python -m src.services.job_manager
```

| Job | Zamanlama | İş |
|-----|-----------|----|
| `generate_predictions` | Her saat başı `:00` | Aktif lokasyonlar için 1-24h tahmin üret + cache. |
| `collect_weather` | `00:30, 06:30, 12:30, 18:30` | Open-Meteo'dan 24h forecast'i `weather_data`'ya yazar. |
| `collect_segment_traffic` | Her N dakika (default 1) | TKM API'den canlı segment hızları → `segment_traffic`. |
| `sync_tunnel_segments` | Günlük `03:00` | TKM tünel segment listesini günceller. |
| `sync_segment_geometry` | Pazartesi `04:00` | TKM segment geometrilerini (LINESTRING) upsert. |
| `archive_segment_traffic` | Her saat `:10` | Saatlik parquet → Backblaze B2. |
| `cleanup_archived_data` | Her saat `:30` | B2'ye verified satıldıktan sonra DB'den temizle. |
| `write_daily_manifest` | Her gün `00:20` | Dünün 24 saatlik manifestini yaz. |
| `backup_schema_metadata` | Pazar `03:00` | Şema snapshot'ı B2'ye. |

---

## 8. Yapılandırma & Çevre

[config/settings.py](config/settings.py) — Pydantic Settings (her sınıf kendi `.env` prefix'iyle):

| Grup | Önemli alanlar |
|------|----------------|
| `DatabaseSettings` (`DB_*`) | `host=localhost, port=5433, name=istanbul_traffic` |
| `RedisSettings` (`REDIS_*`) | `host=localhost, port=6379, cache_ttl_seconds=300` |
| `WeatherSettings` (`WEATHER_*`) | `timezone=Europe/Istanbul, forecast_days=7` |
| `PredictionSettings` (`PREDICTION_*`) | `horizons_str="1,2,3,6,12,24", default_model="lightgbm"` |
| `TkmApiSettings` (`TKM_*`) | `segment_collect_interval_minutes=1, tunnel_sync_hour=3` |
| `AppSettings` | `MODELS_DIR=./models_saved, API_PORT=8000` |

---

## 9. Veritabanı Şeması (özet)

[docker/init.sql](docker/init.sql) tarafından oluşturulur, Alembic migration'ları (`migrations/versions/0001…0006`) ile evrim alır.

- **`traffic_locations`** — sabit lokasyon listesi. `FSM_AVRUPA` id=1.
- **`traffic_measurements`** — hypertable (`time`). Seed CSV + (ileride) canlı toplama buraya yazar.
- **`weather_data`** — hypertable (`time`). Geçmiş (`is_forecast=False`) + forecast (`is_forecast=True`).
- **`predictions`** — hypertable (`created_at`), `(target_time, horizon_hours)` indeksli.
- **`model_registry`** — eğitilmiş modellerin artefakt path'i + metrikleri (`JSONB`), `is_active` flag'i.
- **`segment_traffic`** + **`tunnel_segments`** — canlı TKM verisi (tahmin pipeline'ında doğrudan kullanılmaz, sadece `/comparison` ve gelecek modeller için).

---

## 10. Uçtan Uca Tekrarlanabilir Çalıştırma

```bash
# 1) Docker servislerini ayağa kaldır (TimescaleDB :5433, Redis :6379)
cd docker && docker compose -f docker-compose.dev.yml up -d

# 2) Migration'ları uygula
alembic upgrade head

# 3) (Opsiyonel) Notebook'u baştan koştur — CSV'leri yeniden üretmek için
jupyter nbconvert --execute datasets_for_preprocessing/fsm_avrupa_girisi_data_preprocessing.ipynb

# 4) DB'yi CSV'den doldur
python -m src.scripts.seed_data

# 5) LightGBM modelini eğit + DB'ye registry kaydı
python -m src.scripts.train_model --model lightgbm --version 1.0.0 --location FSM_AVRUPA

# 6) Cron worker'ı başlat (her saat başı tahmin üretir)
arq src.services.job_manager.UnifiedWorkerSettings

# 7) API server
uvicorn src.api.main:app --reload --host 0.0.0.0 --port 8000

# 8) Test
curl http://localhost:8000/api/v1/predictions/FSM_AVRUPA
curl http://localhost:8000/api/v1/predictions/FSM_AVRUPA/6h
curl http://localhost:8000/api/v1/predictions/FSM_AVRUPA/comparison
```

---

## 11. Önemli Tasarım Notları

1. **Train/serve simetrisi:** `TrafficFeatureEngineer` tek sınıf — eğitim sırasında `prepare_training_data` ile batch feature, canlıda `make_prediction_row` ile tek satır üretir. Hesaplama mantığı (sin/cos formülleri, lag offset'leri, rolling pencereleri) aynı yerde tanımlı.
2. **Recursive forecasting:** `y_rec` her step'te tahminle güncellenir; 24h ileri tahmin için 24 adet `predict` çağrısı yapılır. Bu yöntemin dezavantajı, hata birikmesi (error compounding); avantajı ise tek bir multi-step model bakımı yerine tek bir 1-step model ile yetinmek.
3. **Lag/seasonal fallback:** Kritik karar — `y_history` zincirinde boşluk varsa `seasonal_mean[(hour, dow)]` veya `global_mean` (70 km/h) kullanılır. Yeni lokasyon eklendiğinde "soft start" sağlar.
4. **Holiday CSV vs kütüphane:** Eğitim notebook'unda `holidays` Python paketi kullanılır; runtime'da CSV ([tr_holidays_official_and_religious.csv](datasets_for_preprocessing/tr_holidays_official_and_religious.csv)) okunur — paket bağımlılığı yerine deterministik CSV tercih edilmiştir.
5. **Cache TTL = 5 dakika:** Aynı saat içinde tahmin tekrarlanmaz, ancak bir sonraki cron tikte (saat başı) override edilir. TTL `REDIS_CACHE_TTL_SECONDS` ile değiştirilebilir.
6. **Model değiştirilebilirlik:** `PREDICTION_DEFAULT_MODEL=ensemble` yapıldığında ek bir kod değişikliği gerekmez — `ModelFactory` + `glob` pattern'i ilgili dizini bulur.
7. **MAX_SPEED=120 sabiti:** [PredictionService](src/services/prediction_service.py#L33) içinde tanımlı; density hesabını shape'ler. FSM köprüsü için saha gözlemiyle seçilmiş bir referans hız.
8. **`features_used` JSONB:** Her tahmin kaydı, hangi feature değerleriyle üretildiğini saklar — bu sayede sonradan debugging / drift analizi yapmak mümkündür.
