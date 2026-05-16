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

- **Hedef değişken (target):** `GIDISHIZ` (gidiş yönü için) veya `DONUSHIZ` (dönüş yönü için) — saatlik ortalama hız (km/h). Her iki kolon da pipeline tarafından **target = `GIDISHIZ`** kolon adıyla normalize edilir (bkz. [Bölüm 12](#12-çoklu-lokasyon--gidiş-dönüş-pipelineı)).
- **Lokasyonlar:** 6 dedektör × 2 yön = **12 aktif (lokasyon, yön)** kombinasyonu. Detaylı liste [Bölüm 12.1](#121-desteklenen-lokasyonlar)'de.
- **Tahmin ufukları (horizons):** 1h – 24h arası tüm tam saatler (her saat için ayrı kayıt).
- **En iyi model:** LightGBM. Bu doküman'ın ana örneği `FSM_AVRUPA` (dedektör 90, gidiş yönü, lat=41.0879, lon=29.0544).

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

---

## 12. Çoklu Lokasyon + Gidiş/Dönüş Pipeline'ı

İlk 11 bölüm `FSM_AVRUPA` (gidiş) örneği üzerinden anlatılır. Aynı pipeline 6 dedektör × 2 yön = **12 (lokasyon, yön)** için parametrik olarak çalışır. Bu bölüm tek lokasyon ile çoklu lokasyon arasındaki farkları ve eklenen otomasyon araçlarını özetler.

### 12.1 Desteklenen lokasyonlar

[docker/init.sql](docker/init.sql) ve [migrations/versions/0008_add_multi_location_seed.py](migrations/versions/0008_add_multi_location_seed.py) `traffic_locations` tablosuna aşağıdaki 12 kaydı ekler:

| ID | Dedektör (DEDEKTOR) | Yön | `location_code` | Lat | Lon |
|---:|---------------------|-----|-----------------|----:|----:|
|  1 | 90 — FSM Avrupa Girişi | gidiş | `FSM_AVRUPA` | 41.0879 | 29.0544 |
|  3 | 90 — FSM Avrupa Girişi | dönüş | `FSM_AVRUPA_DONUS` | 41.0879 | 29.0544 |
|  4 | 60 — D100 15 Temmuz Avrupa | gidiş | `D100_15TEMMUZ_AVRUPA` | 41.0419 | 29.0344 |
|  5 | 60 — D100 15 Temmuz Avrupa | dönüş | `D100_15TEMMUZ_AVRUPA_DONUS` | 41.0419 | 29.0344 |
|  6 | 558 — D100 Kartal Kavşağı | gidiş | `D100_KARTAL` | 40.9100 | 29.1908 |
|  7 | 558 — D100 Kartal Kavşağı | dönüş | `D100_KARTAL_DONUS` | 40.9100 | 29.1908 |
|  8 | 499 — D100 Kozyatağı | gidiş | `D100_KOZYATAGI` | 40.9772 | 29.1042 |
|  9 | 499 — D100 Kozyatağı | dönüş | `D100_KOZYATAGI_DONUS` | 40.9772 | 29.1042 |
| 10 | 188 — Kumkapı Sahil | gidiş | `KUMKAPI` | 41.0030 | 28.9710 |
| 11 | 188 — Kumkapı Sahil | dönüş | `KUMKAPI_DONUS` | 41.0030 | 28.9710 |
| 12 | 529 — Çağlayan SSK | gidiş | `CAGLAYAN` | 41.0699 | 28.9710 |
| 13 | 529 — Çağlayan SSK | dönüş | `CAGLAYAN_DONUS` | 41.0699 | 28.9710 |

> ID=2 olan `FSM_ANADOLU` ham CSV'de dedektör karşılığı bulunmadığı için `is_active = FALSE` olarak işaretlidir; runtime'da kullanılmaz.

**Yön kolonu (`traffic_measurements.direction`):**
- Köprü dedektörleri (FSM, 15 Temmuz): `avrupa_to_anadolu` (gidiş) / `anadolu_to_avrupa` (dönüş).
- Karayolu/kavşak dedektörleri: `gidis` / `donus`.

### 12.2 Parametrik preprocessing — [src/scripts/preprocess_locations.py](src/scripts/preprocess_locations.py)

Notebook'taki 7 adımı (kolon seç, araç sayısı türet, dedektör filtrele, Open-Meteo Archive'den hava, haftanın günü, tatil flag'i) tek bir parametrik script halinde kodlar. Ham CSV ([datasets_for_preprocessing/01_fsm_veritalebi.csv](datasets_for_preprocessing/01_fsm_veritalebi.csv)) → per-location preprocessed CSV.

**Yön mantığı:**

| Yön | Hız kolonu (`GIDISHIZ` olarak yazılır) | Araç sayısı (`GIDENARACSAYISI`) |
|-----|----------------------------------------|----------------------------------|
| `gidis` | `GIDISHIZ` ham kolonu | `GUAT + GKAT` |
| `donus` | `DONUSHIZ` ham kolonu | `DUAT + DKAT` |

> **Önemli:** Her CSV'de target kolon adı `GIDISHIZ` olarak normalize edilir (yön ne olursa olsun). Bu sayede `TrafficFeatureEngineer` yön farkına duyarsız tek bir kod yolundan çalışır.

**Hava verisi cache'i:** Aynı dedektörün gidiş ve dönüş CSV'leri aynı lat/lon'a sahiptir; Open-Meteo Archive çağrısı `datasets_for_preprocessing/weather_cache/weather_{lat}_{lon}_{start}_{end}.csv` altında cache'lenir, dolayısıyla 12 lokasyon için sadece **6 ağ çağrısı** yapılır.

**Çıktı dizini:** [datasets_for_preprocessing/locations/](datasets_for_preprocessing/locations/) altında her `location_code` için lowercased CSV (örn. `fsm_avrupa.csv`, `kumkapi_donus.csv`).

**Kullanım:**

```bash
# Tek (dedektör, yön)
python -m src.scripts.preprocess_locations --detector-id 188 --direction donus

# Hepsi (12 CSV)
python -m src.scripts.preprocess_locations --all
```

### 12.3 Çoklu lokasyon seed'i — [src/scripts/seed_data.py](src/scripts/seed_data.py)

`LOCATION_REGISTRY` map'i her `location_code` → `(csv_filename, direction_label)` ilişkisini sabitler. Tek script tüm lokasyonları işleyebilir:

```bash
# Tek lokasyon
python -m src.scripts.seed_data --location D100_KARTAL_DONUS
# (csv-path verilmezse registry'den çözer)

# Hepsi (12 lokasyon)
python -m src.scripts.seed_data --all
```

> **Idempotency:** Migration 0009 ile `traffic_measurements`'a `UNIQUE (time, location_id)` ve `weather_data`'ya `UNIQUE (time, location_id, is_forecast)` index'leri eklendi. Seed komutları `ON CONFLICT DO NOTHING` kullanır → **aynı seed birden fazla kez çalıştırılsa bile satır duplicate olmaz**. `collect_weather` cron'u da `WeatherRepository.save_weather_bulk` üzerinden upsert eder (forecast satırlarında yeni `fetched_at` ile değerleri günceller).

### 12.4 Toplu eğitim

`src/scripts/train_model.py` zaten `--location` parametriktir; 12 lokasyonun hepsini sıralı eğitmek için basit bir shell loop yeterli:

```bash
for code in \
  FSM_AVRUPA FSM_AVRUPA_DONUS \
  D100_15TEMMUZ_AVRUPA D100_15TEMMUZ_AVRUPA_DONUS \
  D100_KARTAL D100_KARTAL_DONUS \
  D100_KOZYATAGI D100_KOZYATAGI_DONUS \
  KUMKAPI KUMKAPI_DONUS \
  CAGLAYAN CAGLAYAN_DONUS; do
    csv="datasets_for_preprocessing/locations/$(echo "$code" | tr '[:upper:]' '[:lower:]').csv"
    python -m src.scripts.train_model --model lightgbm --version 1.0.0 \
      --location "$code" --csv-path "$csv"
done
```

Her eğitim için `models_saved/lightgbm/lightgbm_<code>_<version>.lgbm.joblib` artefaktı + `..._features.joblib` state dosyası yazılır ve `model_registry` tablosunda aktif kayıt güncellenir (önceki aktif model `is_active = FALSE` olur).

### 12.5 İlk eğitim sonuçları (LightGBM v1.0.0, 19 feature, GIDENARACSAYISI dahil değil)

| Lokasyon | RMSE | MAE | R² | Yorum |
|----------|-----:|----:|---:|-------|
| `FSM_AVRUPA`                 | 8.39 | — | **0.914** | Köprü gidiş — en iyi |
| `FSM_AVRUPA_DONUS`           | 7.53 | — | 0.802 | Köprü dönüş |
| `D100_15TEMMUZ_AVRUPA`       | 8.72 | — | 0.851 | Köprü gidiş |
| `D100_15TEMMUZ_AVRUPA_DONUS` | 9.11 | — | 0.693 | Köprü dönüş — en düşük R² (köprüler arasında) |
| `D100_KARTAL`                | 8.37 | — | 0.716 | Otoyol gidiş |
| `D100_KARTAL_DONUS`          | 4.57 | — | 0.864 | Otoyol dönüş — düşük RMSE, sıkışmaya yatkın |
| `D100_KOZYATAGI`             | 8.54 | — | 0.875 | Otoyol gidiş |
| `D100_KOZYATAGI_DONUS`       | 5.47 | — | **0.896** | Otoyol dönüş — en iyi (köprü dışı) |
| `KUMKAPI`                    | 5.45 | — | 0.225 | Sahil yolu — düşük R², hız varyansı küçük, model neredeyse ortalama tahmin ediyor |
| `KUMKAPI_DONUS`              | 3.30 | — | 0.241 | Aynı şekilde düşük R² |
| `CAGLAYAN`                   | 8.92 | — | 0.705 | Kavşak gidiş |
| `CAGLAYAN_DONUS`             | 6.60 | — | 0.844 | Kavşak dönüş |

> **Not — Kumkapı düşük R²:** R² varyans açıklama oranıdır; Kumkapı'da hız aralığı dar ve büyük ölçüde sabit (sahil yolu), dolayısıyla "saatlik ortalamayı tahmin et" baseline'ına yakın bir model her durumda düşük R² verecektir. RMSE değerleri (5.4 / 3.3 km/h) tahmin kalitesinin pratikte iyi olduğunu gösterir — R² tek başına yanıltıcı olabilir.

### 12.6 Uçtan uca tekrarlanabilir çalıştırma (tüm lokasyonlar)

```bash
# 1) DB + Redis
cd docker && docker compose -f docker-compose.dev.yml up -d && cd ..

# 2) Migration (yeni lokasyonları seed eder)
alembic upgrade head

# 3) 12 lokasyon için preprocessed CSV üret
python -m src.scripts.preprocess_locations --all

# 4) 12 lokasyon TimescaleDB seed
python -m src.scripts.seed_data --all

# 5) 12 lokasyon için LightGBM eğit (yukarıdaki bash loop)
# ... yukarıdaki for döngüsü ...

# 6) Cron worker + API
arq src.services.job_manager.UnifiedWorkerSettings
uvicorn src.api.main:app --reload --host 0.0.0.0 --port 8000

# 7) Test (örnek)
curl http://localhost:8000/api/v1/predictions/D100_KARTAL_DONUS
curl http://localhost:8000/api/v1/predictions/KUMKAPI/6h
```

### 12.7 Yeni dedektör ekleme rehberi

1. **Koordinat bul:** Yeni dedektörün lat/lon değerini belirle.
2. **`DETECTORS` map'ine ekle:** [src/scripts/preprocess_locations.py](src/scripts/preprocess_locations.py#L48) içindeki sözlüğe `(det_id, (code_gidis, code_donus, name, lat, lon))` tuple'ını ekle.
3. **`LOCATION_REGISTRY` güncelle:** [src/scripts/seed_data.py](src/scripts/seed_data.py#L23) içine iki yeni satır (gidiş + dönüş).
4. **Yeni alembic migration yaz:** `alembic revision -m "add <code> locations"` ile `traffic_locations` INSERT'leri (lat/lon + tip).
5. Sırayla: `alembic upgrade head` → `python -m src.scripts.preprocess_locations --all` → `python -m src.scripts.seed_data --all` → eğitim loop'u.

### 12.8 Production deploy adımları

GitHub Actions deploy pipeline'ı (`.github/workflows/deploy.yml`) image'ları otomatik build edip RPi5'te `docker compose up -d` çalıştırır. Ama **migration ve seed manueldir**, ek olarak:

```bash
# RPi5'te
cd ~/projects/traffic-prediction

# 1) Migration (0008: 12 lokasyon, 0009: UNIQUE indexes + forecast dedupe)
docker compose -f docker-compose.prod.yml exec api alembic upgrade head

# 2) (Opsiyonel) 11 yeni lokasyonu historical data ile seed et
#    CSV'ler image içinde geldiyse:
docker compose -f docker-compose.prod.yml exec api python -m src.scripts.seed_data --all
#    Yoksa SCP ile prod sunucuya kopyala, sonra container içine bind-mount/exec
```

> **CSV gitignore notu:** `.gitignore` `*.csv` içerir; `datasets_for_preprocessing/locations/*.csv` default'ta image'a girmez. Seed yapacaksan ya `git add -f` ile commit edip image'a göm, ya da SCP ile sunucuya at.

**Seed yapılmazsa ne olur?** Migration sonrası yeni 11 lokasyon `traffic_locations`'a eklenir, modeller image içindedir, fakat `traffic_measurements`'ta veri yoktur. Bu lokasyonlar için API:
- `traffic_repo.get_measurements` boş döner → `predictions` tablosu fallback'i de boş → `latest_measurement` da yok → **HTTP 409 InsufficientDataError**.
- Lokasyonlar `collect_segment_traffic` cron'unun beslediği `segment_traffic` tablosundan değil, `traffic_measurements`'tan okunduğu için canlı toplama da otomatik veri sağlamaz.

Yani aktif tahmin üretmek istiyorsan **seed şart**. FSM_AVRUPA mevcut verisi etkilenmez.

### 12.9 Önemli mimari notlar

- **Yön = ayrı lokasyon:** Mimari "1 location_id → 1 model" varsayar. Aynı fiziksel dedektörün gidiş ve dönüş yönleri ayrı `location_code` (ve dolayısıyla ayrı `location_id`, ayrı model artefaktı, ayrı cache key) tutar. `traffic_measurements.direction` kolonu sadece insan-okur etikettir, sorgu/JOIN'lerde kullanılmaz.
- **Per-location model loader:** [src/services/model_loader.py](src/services/model_loader.py) `load_model_for_location(code)` her lokasyonun kendi `lightgbm_<CODE>_<VERSION>.lgbm.joblib` dosyasını lazy-load + process-cache eder. PredictionService artık tek model değil, lokasyon başına model kullanır. Glob pattern'ı regex ile sıkılaştırıldı (KUMKAPI prefix'i KUMKAPI_DONUS ile çakışmıyor).
- **Coğrafi yakınlık → hava verisi paylaşımı:** Aynı dedektörün iki yönü aynı koordinattadır → Open-Meteo Archive cache hit'i preprocessing süresini yarıya indirir.
- **Recursive forecasting yön-bağımsız:** `PredictionService` `location_code` parametriktir; içerideki `make_prediction_row` + recursive lag zinciri yön farkından habersiz çalışır. Her lokasyonun kendi `feature_engineer` state'i (seasonal_mean) `models_saved/lightgbm/lightgbm_<code>_<version>_features.joblib` dosyasından yüklenir.
- **Düşük R² ≠ kötü model:** Kumkapı gibi düşük hız varyansı olan noktalarda R² mekanik olarak düşer. Karar verirken RMSE/MAE gibi mutlak metriklere bakın.
