# Istanbul Traffic Prediction System

## Project Overview
Istanbul hourly traffic density prediction system with multi-horizon forecasting (1h, 2h, 3h, 6h, 12h, 24h).
Predicts traffic speed (GIDISHIZ) for FSM Bridge Europe entrance. Results served via FastAPI, stored in TimescaleDB.

## Architecture: Clean Architecture + SOLID
```
src/
  api/              # Presentation layer (FastAPI)
    main.py         # App init, lifespan, CORS, routes
    dependencies.py # Dependency injection (all DI wiring)
    v1/routes/      # health.py, predictions.py, traffic.py, segments.py, segment_forecast.py (yalnız Redis +
                    #   segment_forecast_metrics okur), admin.py
    v1/schemas/     # Request/response DTOs
  core/             # Domain layer (zero dependencies)
    entities/models.py    # Pydantic domain models (TrafficMeasurement, WeatherData, Prediction, etc.)
    interfaces/__init__.py # ABC contracts (ITrafficModel, ITrafficRepository, IWeatherClient, etc.)
    exceptions/__init__.py # Custom exceptions (InsufficientDataError, ModelNotTrainedError, etc.)
  data/             # Data access layer
    collectors/
      weather_collector.py  # Open-Meteo API client (free, no key)
      segment_collector.py  # TKM API client (httpx+tenacity) → SegmentCollector
    preprocessors/   # Feature engineering & holiday calendar
      holiday_calendar.py   # TEK takvim kaynağı: holidays paketi (yıl yıl, lazy) + calendar_overrides
                            #   cache'i. is_holiday = resmi ∪ Ramazan/Kurban arifesi (28 Ekim hariç,
                            #   eğitimle aynı); is_half_day / is_ramadan / day_info. Saf fonksiyonlar
                            #   DB'ye gitmez — async refresh_calendar_overrides() cache'i doldurur
    repositories/
      traffic_repository.py  # + get_free_flow_speeds (28 gün tkm_segment saatlik hızın p90'ı → /locations free_flow_kmh)
      weather_repository.py
      prediction_repository.py
      segment_repository.py  # segment_traffic + tunnel_segments bulk insert/upsert
      calendar_override_repository.py  # calendar_overrides list/upsert/delete
      model_registry_repository.py     # model_registry: aktif sürüm, sürümler, register/activate (lokasyon başına
                                       #   tek aktif; uq_model_registry_one_active), B2 yedeği bekleyenler
  models/           # ML model adapters (Strategy Pattern)
    catboost_model.py     # CatBoost adapter implementing ITrafficModel
    lightgbm_model.py     # LightGBM adapter (BEST: RMSE=8.02)
    xgboost_model.py      # XGBoost adapter
    random_forest_model.py # RandomForest adapter
    ensemble_model.py     # Weighted ensemble (LGB 50% + XGB 30% + RF 20%)
    model_factory.py      # Registry pattern: ModelFactory.create("lightgbm")
    profile_model.py      # Mevsimsel profil (yerel saat × gün tablosu, tatil/arife → Pazar); retrain üretir, factory'de yok
  services/         # Business logic orchestration
    prediction_service.py  # Main prediction pipeline (recursive multi-horizon forecasting). Lag'ler yalnız
                           #   traffic_measurements'tan; tahminler lag olarak geri beslenmez. Son gerçek ölçüm
                           #   PREDICTION_MAX_DATA_AGE_HOURS'tan eskiyse degraded (seasonal fallback, güven 0.3).
                           #   Model sürümü model_registry'deki aktif satırdan (yoksa MODELS_DIR → imaj)
    model_store.py         # Model dosyaları: kökler MODELS_DIR → imajdaki models_saved/ (2025 dedektör 1.0.0, asla
                           #   silinmez), save_version (model + özellik + 2 .sha256), B2 yedeği models/<KOD>/<sürüm>/;
                           #   profil sürümü aynı ailede .profile.joblib (registry metrics.kind = profile)
    model_loader.py        # Lokasyon başına model yükleyici; cache dosya yoluna bağlı, sürüm değişince (terfi /
                           #   rollback) restart'sız yeniden yükler; profil türünde ProfileTrafficModel döner
    training_data.py       # Faz 5 eğitim verisi: tkm_segment serisi + Open-Meteo Archive hava + takvim; özellikler
                           #   canlıyla aynı; örnek = hedef + 6 lag ölçülmüş, rolling ≥ %75 ölçülmüş (interpolasyon yok);
                           #   < 20 ölçülü saatli yerel gün eğitimden/fit_state'ten/profilden çıkar (full_days_only);
                           #   hava: 3 deneme (RetryingWeatherFetch), olmazsa önbellekteki en yakın CSV + weather_data,
                           #   lokasyon hata sayılmaz, raporda "hava eksik" notu
    backtest.py            # Vektörize recursive backtest (canlı make_prediction_row'la eşdeğer), Window.subset,
                           #   decide_best (yeni aday = challenger/profilin iyisi, %2'den yakınsa profil; şampiyondan
                           #   ≥ RETRAIN_MIN_IMPROVEMENT iyiyse terfi)
    retrain.py             # Haftalık tur: derin backfill (derin günde önce B2 listelemesi, < 20 saat → "B2'de eksik
                           #   gün") → dedektör şampiyonları → yön kapısı → lokasyon başına şampiyon/challenger(a: son
                           #   90 gün, b: 2026-04-26'dan beri)/profil; karar şampiyonun train_to'su sonrasında
                           #   (< RETRAIN_MIN_DECISION_DAYS = 6 gün → karar yok) → terfi (model ya da profil) → budama → B2
    model_worker.py        # retrain_location_models (Pazar 02:00; spawn alt süreçte, run_in_child: rapor ve tepe bellek
                           #   alt süreçten, iptalde sonlandırılır, oom_score_adj=1000 → konteyner OOM'unda önce o ölür)
                           #   + compute_forecast_metrics (05:15) job'ları
    forecast_metrics.py    # location_forecast_metrics (1/6/24 sa MAE, degraded hariç, model_name) + forecast_mae:<KOD>
    direction_profile.py   # 2025 dedektör profiline karşı yön takası ölçütü (retrain kapısı, yeniden eğitilmiş çiftin
                           #   günlük takas kontrolü); referans reference/detector_profiles_2025.json (commit'li)
    worker.py              # ARQ job fonksiyonları: generate_predictions, collect_weather
    segment_worker.py      # ARQ job fonksiyonları: collect_segment_traffic, sync_tunnel_segments
    segment_forecast_worker.py # Segment tahmini job'ları: aggregate_segment_bins, export_daily_segment_bins (son 20
                           #   günde depoda eksik saatleri 15m'den merge_day ile onarır), generate_segment_forecasts
                           #   (15 dk; panel bellekte, son 2 saat 15m'den, 6 sa'te bir tam; ufkun sunulan tahmincisi →
                           #   Redis segfc:*, hepsi TTL'li), evaluate_segment_forecasts (:52 → segment_forecast_metrics,
                           #   saat × ufuk), refresh_segment_profile (Pzt 02:40), segment_forecast_startup (açılış +2 dk),
                           #   backup_segment_artifact (B2 models/segment/<sürüm>/, boyut + SHA-1, b2_backup.json)
    location_measurements.py # TKM 15 dk bin → lokasyon saatlik ölçümü (source='tkm_segment'), eksik saat
                           #   tespiti, 15m → bin deposu → yerel arşiv → B2 sırasıyla backfill (saf mantık + SQL;
                           #   fetcher'lar depoyu yalnız birleştirir, oturmamış günü yazmaz, yerel kopya yalnız
                           #   eksik saat ekleyebiliyorsa denenir; B2 günü önce listelenir, yalnız bekleyen saat ∩
                           #   (B2 − depo) boş değilse indirilir),
                           #   recompute_history (eşleme değişince var olan saatleri yeniden yazar)
    location_worker.py     # materialize_location_measurements (:05), backfill_location_measurements (:25),
                           #   location_startup_catchup (açılışta kuyruğa atılır; on_startup'ı bloklamaz),
                           #   sync_location_segments (05:00; eşleme koruması + Kartal/Kumkapı yön takası;
                           #   kapsama (canlı ∩ geometri / geometri) < LOCATION_GUARD_MIN_COVERAGE → atla, kırık >
                           #   MAX_REMAPS → hiçbirini
                           #   değiştirme + location_mapping:_bulk critical)
    location_guard.py      # 3.3 saf kararları: kayıp segment, aday (±45°, ≤ 200 m, 24 sa canlı), takas MAE'si
    location_mapping.py    # Geometri yardımcıları (haversine, açı, polyline uzaklığı, find_candidates)
    archive_worker.py      # Arşiv job'ları: archive_segment_traffic (:10, önce en yeni saat, başarısızlar
                           #   1→24 sa geri çekilir), cleanup_archived_data (:30, drop_chunks; başarısızsa satır
                           #   DELETE + job False + archive_drop_chunks warning; + yerel kopya tutma süresi),
                           #   enforce_retention_backstop (:40, native retention yerine koşullu silme + disk
                           #   acil durumu), recover_archive (:50, ilk tur dry-run), daily manifest,
                           #   backup_schema_metadata (Pazar 03:00, tablo yedeği), restore_drill (her gün 04:00;
                           #   Pazar ya da önceki tur atlandıysa). B2 kota/yetki hatası turu durdurur, kota retry saymaz
    b2_download_breaker.py # B2 indirme devre kesici, hata sınıfına göre (Redis b2dl:*): kota → 00:00 UTC'ye kadar
                           #   kapalı + warning (2 sıfırlamadan sonra critical); yetki → 24 sa + critical;
                           #   ağ/diğer → 2 ardışık hata → 24 sa + warning; nesne yok sayılmaz. Backfill'de yalnız
                           #   rclone hataları (listeleme/indirme) sayılır; indirilmiş günü işleme hatası açmaz (warning;
                           #   DuckDB OutOfMemoryException → "bellek", "DuckDB bellek sınırı")
    job_manager.py         # Merkezi JOB_REGISTRY + UnifiedWorkerSettings (tüm job'lar burada;
                           #   her job with_heartbeat ile sarılı, max_silence alanı var)
    job_heartbeat.py       # job:last_ok/last_err:{ad} Redis kaydı (functools.wraps — ARQ adları korunur)
    monitor_worker.py      # monitor_system (5 dk) + daily_summary (06:00 UTC) job'ları, health durumu
    monitor_checks.py      # Alarm eşikleri (saf fonksiyonlar): data_stale, tkm_*, job_stale, archive_*
                           #   (backlog yalnız DB'de verisi olan saatlerden; lost hiçbir kontrole girmez),
                           #   archive_recovery_pending, archive_chunks (en eski chunk > retention + 48 sa),
                           #   b2_access (6 sa'de bir; yetki critical, kota warning →
                           #   2 sıfırlamada critical, ağ warning), restore_drill_stale (8 gün), disk,
                           #   predictions_stale, predictions_degraded, secret_expiry, calendar_package,
                           #   segfc_model (segment artefaktı yok), redis_memory (used_memory > %70 maxmemory
                           #   warning, > %85 critical), redis_eviction (INFO stats evicted_keys önceki turdan
                           #   büyük → critical; taban monitor:redis_evicted_keys, TTL'siz ki LRU atamasın),
                           #   segfc_trainer (son başarılı aylık trainer > 35 gün; hiç yoksa artefaktın created_at'i),
                           #   Faz 7a: admin_credentials (critical; api'nin Redis raporu, yoksa worker ortamı),
                           #   archive_download_remote (boş ya da native b2 tipi; rclone listremotes --long, B2
                           #   erişim kontrolüyle 6 sa'te bir), worker_memory (cgroup memory.current − inactive_file /
                           #   memory.max, %70/%85; yerel gün tepesi monitor:worker_mem_peak:<gün> 8 gün TTL),
                           #   disk_forecast (günlük monitor:disk_daily:<gün> 15 gün TTL, ≥ 4 gün doğrusal eğilim
                           #   14 günde %90 → warning), Faz 7b: deploy_rollback (deploy:last rolled_back → warning,
                           #   rollback_failed / failed → critical; sonraki başarılı deploy kapatır)
    admin_credentials.py   # Faz 7.4: ADMIN_CREDENTIALS_ENFORCE=true (prod compose api+worker; APP_ENV'den ayrı) iken
                           #   ADMIN_PASSWORD (< 12 kr) / ADMIN_JWT_SECRET (< 32 bayt) boş,
                           #   bilinen varsayılan ya da zayıfsa admin login + token doğrulaması 503 (site etkilenmez);
                           #   api açılışta + saatlik security:admin_credentials (3 sa TTL, değer yok) yazar
    calendar_worker.py     # refresh_calendar_overrides job'u (saatlik) + worker açılışında yükleme
    tkm_metrics.py         # collect_segment_traffic'in Redis'e yazdığı kayıt/atlanan sayıları, Date takibi
  segment_forecast/  # ~12K TKM segmenti için 15 dk–24 sa hız + yoğunluk sınıfı tahmini
                     # (arşiv → 15 dk bin deposu, profil, graf, özellikler, ufuk başına
                     #  LightGBM, backtest, inference, sentetik veri, CLI). Faz 0'da eklendi, Faz 6a'da canlı.
                     # Backtest her ufukta model / persistence / profil; model en iyi baseline'dan ≥ %2 iyi değilse
                     #  o ufukta baseline sunulur (meta.json serving). Profilde tatil + dini arife = Pazar.
                     #  < 20 saatli günler eğitim/profil/backtest dışı (baş/son kırpılır, aradakiler maskelenir).
                     #  Artefakt manifest.json (boyut + sha256); cli verify-artifact / activate (LATEST atomik);
                     #  booster'lar ilk kullanımda yüklenir (baseline sunulan ufkun modeli belleğe girmez)
                     # Sınıf eşikleri (hız / serbest akış oranı) booster'dan ayrı, eğitimden sonra oturtulur:
                     #  K eşik → 1..K+1 sınıf; meta.json "classes" üretilebilen sınıflar, makro-F1 yalnız onlarda.
                     #  Varsayılan 5 sınıf (4 eşik; Faz 6c); 3 eşikli eski düzen train --n-classes 4
                     # Yoğun (jam_*) = gerçek sınıf ≥ evaluate.JAM_MIN_CLASS = 4 (2026-12-21'e kadar ≥ 3; kolon adları
                     #  aynı, migration yok, docs/ops.md); meta.json jam_min_class, yoksa format_report ≥ 3 yazar
                     # ingest.aggregate_files: saat dosyası başına bir DuckDB sorgusu, Arrow'da birleşir (tam gün tek
                     #  sorguda Pi'de OOM veriyordu); threads ≤ 2, preserve_insertion_order=false, taşma spill_dir'e
                     # trainer.py (Faz 6c): aylık tur — MemAvailable < 4,0 GiB → atla + warning; geometri her tur
                     #  DB'den (segment_geometry) SEGFC_GEOMETRY_PATH'e atomik, olmazsa var olan dosya + warning, o da
                     #  yoksa atla (grafsız yalnız --allow-no-geometry); son 120 gün, n_classes 5, make_latest=False; backtest test örnekleri backtest_samples.parquet; evaluate_artifact şampiyonu
                     #  yalnız data_end'i sonrası aynı örneklerde ölçer (< 6 gün → karar yok), sunulan MAE ortalaması
                     #  ≥ %2 iyiyse activate + B2; rapor report.md + Redis segfc:trainer:last (120 gün TTL) +
                     #  trainer_last.json; tur sonunda son 3 sürüm + aktif + şampiyon dışındakiler silinir (B2'ye
                     #  dokunulmaz). Bellek: FeatureContext anomaliyi (R − profil) saklamaz, gerektiği yerde
                     #  hesaplar; eşik/profil/istatistik satır parçalarıyla (120 gün × 14K segment 3 GB'a sığsın)
  infrastructure/   # Infrastructure concerns
    database/connection.py # SQLAlchemy async engine + session factory
    database/models.py     # ORM models (LocationDB, TrafficMeasurementDB, WeatherDB, PredictionDB,
                           #             SegmentTrafficDB, TunnelSegmentDB, SegmentTraffic15mDB,
                           #             SegmentForecastMetricDB, CalendarOverrideDB, ...)
    cache/redis_manager.py # Redis cache (prediction key format: prediction:{code}:{horizon}h)
    logging/setup.py       # Structured logging config
    notify/                # Bildirim: Telegram (birincil) + SMTP, AlertManager (tekrar bastırma,
                           #   düzelme mesajı; Redis alert:state:{key}; notify_event = durumsuz tek mesaj),
                           #   kanal yoksa no-op
    rclone.py              # Tek rclone komut tabanı (ağ bayrakları + ARCHIVE_RCLONE_EXTRA_ARGS), download_remote
                           #   (ARCHIVE_DOWNLOAD_REMOTE, boşsa ARCHIVE_B2_REMOTE), lsjson/cat/lsf/copyto yardımcıları,
                           #   classify_rclone_error → quota | auth | network | not_found | other (gövdesiz 403:
                           #   aynı remote'ta listeleme çalışıyorsa kota, o da reddediliyorsa yetki; classify_failure);
                           #   Python TimeoutError/ssl/ReadTimeout/ConnectionError → network, f00X host'unda BTK ipucu
  scripts/          # CLI tools
    seed_data.py    # CSV -> TimescaleDB seeder (CSV saatleri Europe/Istanbul olarak yorumlanır)
    backfill_location_measurements.py # Elle saatlik lokasyon ölçümü doldurma (job'la aynı mantık)
    recompute_location_history.py     # Eşleme değişince tkm_segment geçmişini yeniden hesaplama (--dry-run,
                                      #   --show-day); işletim docs/ops.md
    find_nearest_segments.py          # Lokasyon başına aday segment tablosu (dev DB ya da --api)
    check_mapping_direction.py        # Salt okunur yön doğrulama: 2025 dedektör profili vs güncel eşleme
                                      #   (düz/takaslı r+MAE) → docs/reports/yon_dogrulama.md;
                                      #   --export-reference: referans profil JSON'unu yazar
    retrain_models.py               # retrain turunun elle hali (--dry-run --codes --report --no-backfill --notify)
    rollback_model.py               # Aktif model sürümünü değiştir (--location --to --list; model ya da profil)
    archive/        # Arşiv: pipeline (export/yerel kopya → upload → listelemeden SHA-1 doğrulama),
                    #   scheduling (saat seçimi + geri çekilme), recovery + recover CLI (kurtarma, 'lost'; sha256'sı
                    #   tutmayan yerel kopya: okunup satır sayısı tutuyorsa yeniden hash, değilse _quarantine/),
                    #   backstop (koşullu silme), local_copies (yerel kopya tutma süresi), state (archive_state),
                    #   restore_drill (tatbikat + CLI), metadata_backup (tablo yedeği → backups/YYYY-MM-DD/ +
                    #   restore CLI: sha256 doğrular, ON CONFLICT DO NOTHING, lokasyon id çelişkisinde yazmaz)
    source_diff_report.py # TKM saatlik ölçüm vs model seasonal_mean farkı (salt okunur)
    train_model.py  # Tek lokasyon eğitimi: --source db (varsayılan; tkm_segment, MODELS_DIR'e, registry'de pasif,
                    #   --activate) | --source csv (eski 2025 yolu)

config/settings.py  # Pydantic Settings (DB, Redis, Weather, Prediction, App, TkmApi, Archive,
                    #                    SegmentForecast, Retrain)
docker/docker-compose.dev.yml  # TimescaleDB (port 5433) + Redis (6379) + pgAdmin
docker-compose.prod.yml        # Pi: TimescaleDB 2.29.1-pg16 + Redis 7.4.10 tag+digest sabit; kendi imajları
                               #   ${IMAGE_TAG:-latest}; api/frontend portları yalnız 127.0.0.1 (Docker ufw'yi atlar)
deploy/deploy.sh               # Pi'de deploy (Faz 7b): trainer bekle (≤ 90 dk) → sha etiketini çek → up -d
                               #   --remove-orphans (down yok) → smoke → .deploy_state ilerlet ya da önceki etikete dön;
                               #   yerel latest = canlıdaki; Redis deploy:last (90 gün) → monitor deploy_rollback
deploy/smoke_test.py           # stdlib: health 200 + data_age < 600 (+ segfc:meta varsa meta 200), 5 dk
docker/init.sql     # DB schema with hypertables
migrations/         # Alembic migrations (0001→0023; 0023 predictions retention 180 gün)
docs/PLAN_OTONOM_CALISMA.md  # Otonom çalışma planı (fazlar + Faz Raporları)
docs/ops.md                  # İşletim: alarm anahtarları, Telegram/healthchecks.io/UptimeRobot kurulumu
```

## Key Design Patterns
- **Strategy Pattern**: ITrafficModel interface, multiple model adapters swappable via config
- **Repository Pattern**: Data access abstracted behind interfaces (ITrafficRepository, etc.)
- **Dependency Injection**: FastAPI Depends() wires everything in dependencies.py
- **Facade Pattern**: PredictionService orchestrates repos + model + cache + weather
- **Factory Pattern**: ModelFactory creates model instances by name

## Tech Stack
- **API**: FastAPI (async), uvicorn
- **DB**: PostgreSQL + TimescaleDB (hypertables for time-series)
- **Cache**: Redis (5min TTL for predictions)
- **ORM**: SQLAlchemy 2.0 async
- **ML**: LightGBM, XGBoost, CatBoost, RandomForest, scikit-learn
- **Weather**: Open-Meteo API (free, no key required)
- **Jobs**: ARQ (async Redis queue)
- **Migrations**: Alembic
- **Python**: 3.11+

## ML Pipeline
- **Target**: GIDISHIZ (traffic speed km/h)
- **Best Model**: LightGBM (RMSE=8.02, R2=0.928 with vehicle count feature)
- **Features (19-20)**:
  - Cyclical temporal: hour_sin/cos, dow_sin/cos, month_sin/cos, day_sin/cos
  - Lag: lag_1, lag_2, lag_3, lag_24, lag_48, lag_168
  - Rolling: roll24, roll168
  - Exogenous: RAIN_MM, SNOWFALL_CM, TATIL, GIDENARACSAYISI (optional)
- **Recursive forecasting**: Predictions feed back as lag features for multi-step ahead

## Data
- **Source CSV**: datasets_for_preprocessing/07_fsm_avrupa_girisi_weather_dow_tatil.csv (~8016 rows)
- **Columns**: TARIH, ZAMAN, GIDISHIZ, GIDENARACSAYISI, RAIN_MM, SNOWFALL_CM, DAY_OF_WEEK_NUMBER, TATIL
- **Holiday CSV**: datasets_for_preprocessing/tr_holidays_official_and_religious.csv
- **Notebooks**: fsm_avrupa_girisi_prediction/*.ipynb (model comparisons, preprocessing)

## Commands
```bash
# Docker
cd docker && docker compose -f docker-compose.dev.yml up -d

# Data seeding
python -m src.scripts.seed_data

# Model training (tek lokasyon, DB'den; dev'de MODELS_DIR imajdaki models_saved/ olmamalı)
MODELS_DIR=./models_retrained python -m src.scripts.train_model --location FSM_AVRUPA
# Haftalık yeniden eğitimin elle hali (önce dry-run: DB'ye ve model dizinine yazmaz) ve rollback; işletim docs/ops.md
python -m src.scripts.retrain_models --dry-run --no-backfill
python -m src.scripts.rollback_model --location KUMKAPI --list

# Deploy: main push'u derler ve deploy eder; belirli etikete dönüş/ilerleme (derlemesiz) workflow_dispatch tag ile
gh workflow run deploy.yml --ref main -f tag=sha-1a2b3c4      # GitHub yoksa Pi'de: bash deploy/deploy.sh sha-1a2b3c4

# API server
uvicorn src.api.main:app --reload --host 0.0.0.0 --port 8000

# Tüm job'ları tek process'te çalıştır (tavsiye edilen)
arq src.services.job_manager.UnifiedWorkerSettings

# Kayıtlı job'ları ve zamanlamalarını listele
python -m src.services.job_manager

# Migrations (upgrade head + şema drift kontrolü; deploy'da otomatik koşar)
python -m src.scripts.migrate

# Testler: birim (DB yok) / entegrasyon (dev compose gerekir)
pytest tests/unit -q
pytest tests/integration -m integration
# Yerelde 6379 başka projenin Redis'iyle doluysa dev Redis'i 6380'de aç (o container'a dokunma):
cd docker && docker compose -f docker-compose.dev.yml -f docker-compose.dev.redis6380.yml up -d timescaledb redis
# ve komutları REDIS_PORT=6380 ile çalıştır

# Segment tahmini CLI (eğitim/ingest elle; tüm alt komutlar: --help)
python -m src.segment_forecast.cli synth --out /tmp/synth --days 63 --segments 500
python -m src.segment_forecast.cli ingest --archive-root /tmp/synth --from 2026-09-20 --to 2026-11-22 --store /tmp/synth_bins
python -m src.segment_forecast.cli train --store /tmp/synth_bins --geometry /tmp/synth/segment_geometry.json --models-dir /tmp/synth_models
# Gerçek veri: ingest-b2 (indirme remote'undan gün gün; --threads/--memory-limit), export-geometry, predict
# Bin deposunun gün/saat/satır durumu (eksik saatli günler işaretli): store-status --store <dir> [--incomplete]
# Artefakt: verify-artifact --version <v> (manifest), activate --version <v> (doğrularsa LATEST); Pi'ye kopyalama docs/ops.md
# Aylık trainer (prod: compose --profile train run --rm trainer, systemd timer deploy/systemd/; docs/ops.md "Aylık trainer")
python -m src.segment_forecast.cli trainer --no-backup
python -m src.segment_forecast.cli evaluate-artifact --version <aday> [--promote]

# Arşiv kurtarma (recover_archive job'unun elle hali; önce --dry-run; ARCHIVE_RECOVERY_ENABLED=false iken de çalışır)
python -m src.scripts.archive.recover --dry-run
# Geri yükleme tatbikatı (indirme remote'undan bir saat; --hour UTC) ve tablo yedeğinden geri yükleme
python -m src.scripts.archive.restore_drill --dry-run
python -m src.scripts.archive.metadata_backup restore --date YYYY-MM-DD --dry-run
```

## Şema Yönetimi
- Şemanın tek doğruluk kaynağı **alembic migration'larıdır**. `docker/init.sql` yalnızca
  boş bir postgres volume'ünde bir kez çalışır (çekirdek şema) — yeni tablo/kolon
  oraya değil, `migrations/versions/` altına yazılır.
- Compose'daki tek seferlik `migrate` servisi her deploy'da `src.scripts.migrate`
  çalıştırır; `api` ve `worker` onun başarıyla bitmesini bekler.
- Tüm migration'lar idempotent (`IF NOT EXISTS` / guard'lı) — init.sql ile kurulmuş
  DB üzerinde de baştan koşabilir.
- `src.scripts.migrate` önce `upgrade head` koşar, sonra ORM metadata'sındaki tabloları
  DB ile karşılaştırır; hâlâ eksik tablo varsa `alembic_version` yanlış revision'da takılı
  kalmış demektir → `stamp base` + tüm zincir yeniden koşar (self-heal). Kontrol upgrade'den
  önce yapılmaz; yoksa yeni tablo ekleyen her migration deploy'da tüm zinciri tetiklerdi.
- DB koddan ileride (önceki imaja geri dönüş; DB'deki revision bu imajın migration'larında yok ya da upgrade
  "Can't locate revision"): migrate uyarı loglar, exit 0; upgrade / stamp / self-heal yok, şema geri alınmaz
  (Faz 7.6, docs/ops.md "Geri dönüş ve şema"). Migration'lar yalnız ekleme yapar ki eski kod yeni şemayla çalışsın.
- `segment_geometry` verisi worker başlangıcında boşsa otomatik doldurulur
  (`_ensure_segment_geometry`), ardından lokasyon koordinatları segment orta
  noktalarına hizalanır.
- Lokasyon ↔ TKM segment eşlemesi DB'de: `traffic_locations.segment_ids` (INTEGER[]),
  `segment_bearing`, `mapping_updated_at` (migration 0017; 12 lokasyonun hepsi 0019'dan beri eşlemeli).
  Kodda sabit eşleme tablosu yok; /locations ve /comparison bu kolonları okur. Eşlemeyi yalnız
  migration (guard'lı UPDATE) ya da sync_location_segments değiştirir; değişince geçmiş
  recompute_location_history ile yeniden hesaplanır.
- Migration'lar `src` import etmez (tests/unit/test_migrate.py); gereken SQL migration içinde sabit metin.
- `text()` SQL'inde `:ad::tip` yazma: SQLAlchemy ardından `:` gelen adı bind saymaz, sorgu Postgres'e ham gider
  (drop_chunks 2026-05 → 2026-12 bu yüzden kırıktı). `CAST(:ad AS tip)`; tests/unit/test_sql_text_binds.py yakalar.
- Model özellikleri yerel saatle (Europe/Istanbul) hesaplanır: aware zaman damgaları
  `feature_engineer.local_time` ile çevrilir, naive = yerel kabul edilir. asyncpg naive
  datetime'ı process'in yerel saat dilimiyle timestamptz'ye çevirir; DB'ye naive zaman yazma.

## API Endpoints
- `GET /api/v1/health` - Health check (DB/Redis + monitor_system'in Redis'e yazdığı
  `data_age_seconds`, `archive_backlog_hours`, `open_alerts`, `jobs`; veri 10 dk'dan eskiyse `degraded`)
- `GET /api/v1/predictions/{location_code}` - Get predictions (all horizons; her tahminde `degraded: bool`)
- `GET /api/v1/predictions/{location_code}/{horizon}h` - Specific horizon
- `GET /api/v1/traffic/{location_code}` - Traffic measurements
- `GET /api/v1/locations[/{code}]` — lokasyonlar + segment eşlemesi + `free_flow_kmh` (son 28 günün saatlik ölçülmüş
  hızının p90'ı, < 50 saatte null)
- `GET/POST /api/v1/admin/calendar-overrides`, `DELETE /api/v1/admin/calendar-overrides/{YYYY-MM-DD}` —
  elle takvim istisnaları (admin JWT; kind = holiday | half_day | workday). Yazma sonrası API
  cache'i anında, worker cache'i saatlik yenilenir. Admin panelinde "Ayarlar → Takvim istisnaları"
- `GET /api/v1/segments/forecast?horizon=60` (Redis segfc:h:{dk} ham JSON; yoksa 404, desteklenmeyen ufuk 422),
  `/segments/forecast/meta` (sürüm, sunulan tahminci, backtest), `/segments/forecast/segment/{id}`,
  `/segments/forecast/metrics?hours=24` (segment_forecast_metrics n-ağırlıklı + backtest)
- Frontend: canlı haritada ufuk seçici (Şimdi + 8 ufuk; tahmin yoksa canlıya düşer). TKM sınıfı → renk / etiket
  eşlemesinin tek kaynağı `frontend/src/utils/congestion.js` (canlı harita, tahmin ufukları, lokasyon tahminleri,
  PredictionPanel, ComparisonPage): 1 Serbest · 2 Açık · 3 Akıcı · 4 Yoğun · 5 Çok Yoğun, İBB canlı haritasının
  paleti; etiketler sınıf renginde çip, koyu/uydu katmanında 5'e açık kontur (segment-casing pane). Lokasyon tahmini: hız ((1 − density) × 120) / free_flow_kmh → RATIO_BOUNDS (0,96 / 0,84 / 0,365 / 0,20,
  bin deposundan); free_flow_kmh yoksa eski yoğunluk eşikleri (0,25 / 0,5 / 0,75 → 1–4)

## Configuration
- `.env` file (see `.env.example` — otonom plan ile eklenen değişkenler orada açıklamalı)
- SEGFC_* (segment tahmini) → `.env.example`; prod'da compose worker'a ARTIFACTS_DIR / BINS_DIR / GEOMETRY_PATH'i
  volume altına sabitler (/var/lib/traffic-archive/segment_forecast/models, …/segment_bins, …/segment_geometry.json)
- PREDICTION_MAX_DATA_AGE_HOURS=3 (bundan eski gerçek ölçümle tahmin degraded)
- LOCATION_GUARD_MIN_COVERAGE=0.80, LOCATION_GUARD_MAX_REMAPS=3 (sync_location_segments; .env.example)
- SEGFC_TRAINER_* (aylık segment trainer: gün, örnek sayısı, bellek kapısı, karar eşikleri; .env.example). compose
  `trainer` servisi `profiles: [train]` (`up` başlatmaz), mem_limit 3584m, oom_score_adj 1000, DB'ye yalnız geometri
  için bağlanır; konteyner sınırlarının
  toplamı RAM'i aştığı için tur başlamadan MemAvailable'a bakar (docs/ops.md "Bellek bütçesi")
- RETRAIN_* (yeniden eğitim; .env.example). MODELS_DIR: prod'da compose sabitler
  (/var/lib/traffic-archive/models, api'de salt okunur); retrain imajdaki models_saved/'e yazmayı reddeder.
  Registry boşsa tahmin imajdaki 1.0.0 modeline düşer; ilk retrain 12 modeli 1.0.0 / detector-2025 kaydeder
- Prod bellek: worker `mem_limit: 2560m` + `MALLOC_ARENA_MAX=2` + `ARROW_DEFAULT_MEMORY_POOL=system` (compose;
  mimalloc havuzu parquet okumasından sonra ~230 MB tutuyordu); worker süreci, segment tahmini (+378 MB kalıcı),
  retrain alt süreci ve DuckDB (SEGFC_DUCKDB_MEMORY_LIMIT) bu sınırı paylaşır. Bütçe docs/ops.md "Bellek bütçesi (Pi)"
- ADMIN_CREDENTIALS_ENFORCE (varsayılan false; prod compose api + worker'a "true") + ADMIN_PASSWORD / ADMIN_JWT_SECRET:
  varsayılan, boş ya da zayıfsa admin girişi kapalı +
  admin_credentials critical; değeri openssl rand ile üretip sed ile .env'e yazma, api --force-recreate (docs/ops.md
  "Admin kimlik bilgileri"). Bilinen varsayılanlar admin_credentials.KNOWN_DEFAULT_*; .env.example'la testte eşitlenir.
  APP_ENV yalnız log biçimi (production → JSON); ops logları grep'le okuduğu için admin kontrolü ona bağlanmadı
- Saklama süreleri tek tabloda: docs/ops.md "Saklama süreleri" (predictions 180 gün native, 15m 21 gün native,
  segment_forecast_metrics 90 gün job, segment_traffic arşive bağlı; traffic_measurements / weather süresiz)
- Deploy (Faz 7b): GHCR paketleri public, Pi'de `docker login` yok. Etiket `sha-<7>`; `.deploy_state` (current,
  previous, at) deploy dizininde. Pi'de `docker compose pull` çalıştırma (yerel latest canlıdakini gösterir). Compose
  ağı değişirse bakımda bir kez `down` gerekir. İşletim ve TimescaleDB/Redis yükseltmesi: docs/ops.md "Deploy ve geri
  dönüş", "Sürüm sabitleme ve yükseltme"
- Dockerfile tabanı `python:3.11-slim-trixie` (Debian 13, pg_dump 17); etiket sabit ki Debian sessizce değişmesin
- Redis: maxmemory 512mb + volatile-lru (compose); yalnız TTL'li anahtarlar atılır, yeni cache anahtarı TTL'siz
  yazılmaz. monitor redis_memory %70'te warning, %85'te critical; evicted_keys artarsa redis_eviction critical
  (docs/ops.md "Redis belleği")
- Bin deposu (`BinStore`) gün başına bir parquet; `merge_day` mevcut satırı korur, depoyu yalnız açık
  `--overwrite` (ingest / ingest-b2 CLI) kısaltabilir
- ARCHIVE_DOWNLOAD_REMOTE: içerik indiren her yol (backfill, ingest-b2, B2 erişim kontrolü, restore drill)
  bunu kullanır, boşsa ARCHIVE_B2_REMOTE. B2'nin native indirme host'ları (f00X) BTK engelli → prod'da
  S3 endpoint'li salt okunur `b2s3:traffic-archive`. Yükleme/doğrulama/listeleme ARCHIVE_B2_REMOTE'ta;
  orada tek nesneye dokunan işlem (tek dosya kaynaklı copy, copyto, cat) yok: b2 backend'i f00X'e HEAD atar.
  Tek dosya da geçici klasörden klasör kopyasıyla yüklenir (uploader.upload_file)
- ARCHIVE_LOCAL_KEEP_DAYS=35, ARCHIVE_BACKSTOP_DAYS=10, ARCHIVE_EMERGENCY_DISK_PCT=90,
  ARCHIVE_RECOVERY_ENABLED / _HOURS_PER_RUN → `.env.example`, işletim `docs/ops.md` "Arşiv"
- segment_traffic'te native retention yok (0018 kaldırdı): DB'den silme yalnız verified ya da geçerli yerel
  kopyalı saatlerde (enforce_retention_backstop); archive_state.status'ta 'lost' terminaldir
- B2 hata sınıfları tek yerde (rclone.classify_rclone_error); kota 403'ü genel indirme hatası değil "B2 günlük
  kotası doldu" der, yol 00:00 UTC'ye kadar kapanır. Yeni rclone çağrısı hatayı RcloneError(output=stderr) ile
  fırlatmalı ki sınıflanabilsin. İşletim: docs/ops.md "B2 hata sınıfları", "Geri yükleme tatbikatı", "Tablo yedeği"
- Takvim için env yok: tatiller `holidays` paketinden (sürüm constraints.txt'te sabit), istisnalar
  admin panelinden. `datasets_for_preprocessing/tr_holidays_official_and_religious.csv` yalnız
  notebook'lar ve eski-anlam testi için (imaja girmez)
- NOTIFY_* (Telegram/SMTP, tekrar aralıkları), MONITOR_*, HEALTHCHECK_PING_URL,
  SECRET_EXPIRY_<AD>=YYYY-MM-DD → `.env.example`, kurulum `docs/ops.md`
- `.env`'de değerin yanına aynı satırda yorum yazma (`KEY=   # not`): python-dotenv yorumu değer
  olarak okur (örn. REDIS_PASSWORD'e yorum metni girer, Redis URL'si `#`'te kırılır)
- DB_PORT=5433 (to avoid conflicts)
- PREDICTION_HORIZONS=1,2,3,6,12,24
- DEFAULT_MODEL=lightgbm
- TKM_SEGMENT_COLLECT_INTERVAL_MINUTES=5  (1-60 arası, default 5)
- TKM_TUNNEL_SYNC_HOUR=3                  (günlük sync saati, default 03:00)
- TKM_TIMEOUT_SECONDS=30
- TKM_MAX_RETRIES=3

---

## STATUS: Completed
- [x] Project structure (Clean Architecture)
- [x] Docker setup (TimescaleDB + Redis)
- [x] DB schema with hypertables (init.sql)
- [x] Domain models (Pydantic entities)
- [x] Abstract interfaces (SOLID DIP)
- [x] Repository layer (traffic, weather, prediction)
- [x] Weather collector (Open-Meteo)
- [x] FastAPI app with routes
- [x] Redis cache manager
- [x] CatBoost model adapter
- [x] SQLAlchemy ORM models
- [x] Alembic configuration
- [x] Dependency injection setup
- [x] Config/settings (Pydantic)
- [x] Jupyter notebook analysis (7 models compared)

## STATUS: Completed (Phase 2)
- [x] DB schema update: snowfall column added (Alembic migration + init.sql)
- [x] Data seeding script (7714 rows CSV -> TimescaleDB) - src/scripts/seed_data.py
- [x] Model adapters: LightGBM, XGBoost, RandomForest, Ensemble (Strategy pattern)
- [x] Model factory (ModelFactory registry pattern) - src/models/model_factory.py
- [x] Feature engineering module - src/data/preprocessors/feature_engineer.py
- [x] Holiday calendar module - src/data/preprocessors/holiday_calendar.py
- [x] Training pipeline CLI - src/scripts/train_model.py (LightGBM RMSE=8.41, R2=0.914)
- [x] Prediction service rewrite (recursive multi-horizon forecasting)
- [x] ARQ worker (replaced APScheduler) - src/services/worker.py
- [x] Dependencies.py update (ModelFactory + FeatureEngineer DI)
- [x] Settings fix (CORS_ORIGINS and PREDICTION_HORIZONS CSV parsing)
- [x] E2E verification: seed -> train -> model saved + registered in DB

## STATUS: Completed (Phase 3 — Canlı Veri Toplama)
- [x] TKM API collector (segment_collector.py) — 12K+ segment, retry, timeout
- [x] DB tabloları: segment_traffic (hypertable) + tunnel_segments
- [x] ORM: SegmentTrafficDB + TunnelSegmentDB
- [x] Repository: SegmentRepository (chunk'lı bulk insert, upsert)
- [x] Worker: segment_worker.py (collect_segment_traffic + sync_tunnel_segments)
- [x] Config: TkmApiSettings (interval, timeout, retry, tunnel sync hour)
- [x] Job Manager: job_manager.py — JOB_REGISTRY + UnifiedWorkerSettings
- [x] Alembic migrations: 0002 (tablolar) + 0003 (unique constraint)

## STATUS: Otonom çalışma planı (docs/PLAN_OTONOM_CALISMA.md)
- [x] Faz 0 — segment_forecast modülü + migration 0015 eklendi (job/API'ye bağlı değil);
      migrate self-heal sırası düzeltildi
- [x] Faz 1 — izleme ve alarm: notify katmanı, job heartbeat, monitor_system + daily_summary,
      healthchecks.io ping, /health genişletmesi, docs/ops.md
- [x] Faz 2 — otomatik takvim: holiday_calendar paket tabanlı tek kaynak, calendar_overrides
      (migration 0016 + admin API/panel + saatlik cache), monitor calendar_package kontrolü
- [x] Faz 3a — canlı veri: lokasyon eşlemesi DB'de (migration 0017), 15 dk özet + saatlik lokasyon
      ölçümü + kendini tamamlayan backfill job'ları, tahmin-lag dalı kaldırıldı (degraded mod),
      özellikler yerel saatle, predictions_degraded alarmı
- [x] Faz 3b — kalan 8 lokasyonun eşlemesi + 15 Temmuz düzeltmesi (migration 0019), 15 Temmuz geçmişinin
      yeniden hesaplanması (CLI), sync_location_segments (3.3) + Kartal/Kumkapı yön takası alarmı;
      review: bin deposu kısalmaz (merge_day, store-status), guard kapsama kapısı + toplu sınır,
      yön doğrulama raporu (docs/reports/yon_dogrulama.md)
- [x] Faz 4a — arşiv kurtarma ('lost' + tek mesaj), head-of-line blocking yok (en yeni saat önce + geri
      çekilme), native retention → koşullu silme (migration 0018), tek rclone komut tabanı, ayrı indirme
      remote'u (BTK), indirme devre kesici, B2 erişim kontrolü, yerel kopya tutma süresi
- [x] Faz 4b — restore drill (her Pazar, indirme remote'uyla; uyuşmazlık critical, 3 atlama warning, 8 gün
      bayatlık), tablo yedeği backups/YYYY-MM-DD/ + restore CLI (4.5), rclone hata sınıflandırması (kota /
      yetki / ağ / nesne yok) devre kesici + b2_access + arşiv turlarında (4.3 kalanı + 4.6)
- [x] Faz 5 — yeniden eğitim: DB'den eğitim (tkm_segment), model deposu volume'de + registry'den aktif sürüm
      (restart'sız), haftalık şampiyon/challenger/profil backtest'i (14 gün, 1+24 sa) + yön kapısı, B2 model
      yedeği, rollback CLI, location_forecast_metrics + forecast_mae alarmı (migration 0020); ilk koşu
      docs/reports/faz5_ilk_egitim.md
- [x] Faz 5b — en iyi tahminci: mevsimsel profil sunulabilir model türü (ProfileTrafficModel, tatil/arife → Pazar),
      şampiyon yalnız train_to sonrasında değerlendirilir, yeni aday (challenger/profil, yakınsa profil) şampiyondan
      ≥ %2 iyi olmalı, parça günler
      eğitimden çıkar, derin B2 günü indirmeden önce listelenir, metriklerde model_name (migration 0021)
- [x] Faz 6a — segment tahmini canlı: ilk eğitim (14.246 segment, report.md Faz Raporu'nda), ufuk başına sunum seçimi
      (model / persistence / profil, %2 kuralı), job'lar + Redis (volatile-lru, 512mb) + API, saatlik toplu
      segment_forecast_metrics (migration 0022, 90 gün), artefakt manifest + activate + B2 yedeği, monitor
      segfc_model / segfc_backup / redis_memory
- [x] Faz 6b — frontend ufuk seçici + tek sınıf→renk/etiket kaynağı (congestion.js), TKM sınıf anlamı raporu
      (etiket değişikliği kullanıcı kararında), sınıf kümesi meta'da (classes, --n-classes), monitor redis_eviction
      + redis_memory %85 critical
- [x] Faz 6b2 — sınıf etiketleri ve paleti İBB canlı haritasının eşlemesi (congestion.js tek kaynak, popup çubuğu
      sınıf / 5), yoğun = sınıf ≥ 4 (backtest raporu, canlı jam_*, /metrics jam_min_class), lokasyon tahminleri 5 sınıf
      (free_flow_kmh + bin deposundan oran sınırları), PredictionPanel aynı kaynağa bağlı
- [x] Faz 6c — aylık segment trainer: compose trainer servisi (profiles train, 3,5g, oom_score_adj 1000) + systemd timer
      (ayın 2–8'i Salı–Cumartesi 01:30 UTC, --once-per-month), bellek kapısı, 120 gün / 5 sınıf, evaluate-artifact
      (şampiyon yalnız train_to sonrası, < 6 gün karar yok, %2 terfi kuralı) + activate + B2, segfc:trainer:last,
      monitor segfc_trainer; 120 günün 3 GB'a sığması için özellik/eşik/profil bellek düzeltmeleri (çıktı aynı);
      review: geometri her tur DB'den (yoksa tur atlanır), sürüm temizliği (son 3 + aktif + şampiyon)
- [x] Faz 7a — güvenlik ve izleme (kod tarafı): admin kimlik bilgisi kapısı (7.4), migrate DB-ileride toleransı (7.6 kod
      kısmı), indirme remote'u uyarısı (7.8), holiday testi yerelden bağımsız (7.9), worker belleği + disk dolma tahmini
      alarmları, predictions retention 180 gün (migration 0023), parça gün logu özet, Dockerfile trixie
- [x] Faz 7b — deploy güvenliği (kod tarafı): GHCR public (PAT login kaldırıldı), TimescaleDB/Redis tag+digest,
      loopback portlar, sha etiketiyle deploy + smoke test + otomatik geri dönüş + workflow_dispatch tag, deploy:last +
      monitor deploy_rollback (tatbikat Pi'de kullanıcıda)
- [ ] Faz 7c (7.7 runbook + 7.5 yayın yolu, ufw/Docker, Pi'deki diğer projeler), Faz 8: plan dosyasında; raporlar
      "Faz Raporları"nda

## STATUS: Future
- [ ] segment_traffic için TimescaleDB retention policy (30-90 gün)
- [ ] Web/mobile frontend with Istanbul map visualization
- [x] Model retraining automation (Faz 5)
- [x] Monitoring & alerting (Faz 1; sonraki fazlar kendi kontrollerini monitor_checks'e ekler)
- [ ] CI/CD pipeline
- [ ] Unit & integration tests
