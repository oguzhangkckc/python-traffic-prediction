# Backblaze B2 Arşivleme Sistemi — TODO

Mevcut Google Drive backup yapısından, **canlı veri Raspberry'de (son 24h) + tüm geçmiş B2'de saatlik Parquet** modeline geçiş.

**Mimari karar:** Archiving tamamen projenin içinde ARQ job olarak çalışır. Cron veya bash wrapper yoktur.
Scheduling `src/services/job_manager.py` içinde, iş mantığı `src/scripts/archive/` modüllerinde.

---

## Güvenlik Prensipleri (Değiştirilemez)

```
1. Veri DB'den ASLA doğrudan silinmez — bir saat yalnızca B2'de doğrulanmışsa (status verified/cleaned)
   YA DA aynı diskte geçerli yerel kopyası varsa (sha256'sı archive_state ile tutan parquet) silinir
2. 'verified' = dosya B2'de var + boyut eşleşiyor + B2'nin yüklemede hesapladığı SHA-1 yerel dosyanınkiyle
   eşleşiyor (listelemeden okunur, indirme yok). İndirip tam okuma kontrolü Faz 4b restore drill'inde,
   örneklemeyle
3. Herhangi bir adımda hata → status='failed' → DB'ye dokunulmaz → bir sonraki run retry eder
4. Pi kapalı kaldığında biriken saatler DB'de beklemeye devam eder. Her run önce vadesi gelmiş en yeni
   saati, sonra kalan bütçeyle en eskileri işler; başarısız saat 1, 2, 4 … 24 saat arayla yeniden
   denenir ve yeni saatleri bloklamaz
5. Her run'da en fazla ARCHIVE_MAX_CATCHUP_HOURS saat işlenir → ani yük yok
6. Sıra asla bozulmaz: Export → Upload → Verify → Manifest → DB'den Sil
```

---

## 0. Kararlar (Tamamlandı)

- [x] **B2 client**: `rclone` — server'da zaten kurulu
- [x] **Parquet engine**: `pyarrow`
- [x] **Cleanup yöntemi**: `DELETE WHERE collected_at >= bucket AND < bucket+1h`
- [x] **Arşivlenecek tablolar**: şimdilik yalnızca `segment_traffic`; diğerleri ileriye
- [x] **Idempotency**: `verified|cleaned` → skip; `failed` → retry
- [x] **B2 bucket adı**: `traffic-archive` | **rclone remote**: `b2:traffic-archive` | API key `.env`'de `BACKBLAZE_API_KEY`
- [x] **Scheduling**: cron/bash yok — tüm job'lar ARQ (`job_manager.py`) içinde
- [x] **Catch-up**: Pi kapalıyken biriken saatler sistem açılınca en eskiden yeniye, max N saat/run işlenir
- [ ] **Eski `scripts/backup.sh`** ne zaman silinsin (öneri: yeni sistem 2 hafta stabil olduktan sonra)

---

## 1. Altyapı / Bağımlılıklar

- [ ] B2 bucket oluştur (`traffic-archive`): lifecycle → hiç silme; versioning → keep only last
- [ ] B2 application key üret (sadece bu bucket için, write+read+list)
- [ ] Raspberry'de `rclone config` ile `b2` remote yapılandır (account ID + API key)
- [ ] `rclone config` dosyasını güvenli yere taşı (`~/.config/rclone/rclone.conf`, mode 600)
- [ ] `pyarrow` bağımlılığını `requirements.txt` / `pyproject.toml`'a ekle
- [ ] `/var/lib/traffic-archive/exports` dizinini oluştur (Raspberry'de, doğru permission)

---

## 2. `.env` ve Settings

- [x] `.env`'e `ARCHIVE_*` değişkenleri eklendi
- [ ] `.env.example`'a `ARCHIVE_*` bölümünü ekle (açıklama yorumuyla)
- [ ] `config/settings.py`'de `ArchiveSettings` Pydantic sınıfı:
  ```python
  enabled: bool = True
  local_dir: Path = Path("/var/lib/traffic-archive/exports")
  b2_remote: str = "b2:traffic-archive"
  retention_hours: int = 24          # DB'de tutulacak minimum saat
  hour_lag: int = 1                  # kaç saat önce tamamlanmış sayılır
  max_catchup_hours: int = 3         # tek run'da işlenecek max saat (yük kontrolü)
  parquet_compression: str = "snappy"
  parquet_row_group: int = 100_000
  rclone_bin: str = "/usr/bin/rclone"
  rclone_config: str = "/home/oguzhan/.config/rclone/rclone.conf"
  backfill_batch_size: int = 24      # backfill CLI'da tek seferde kaç saat
  backfill_delay_seconds: float = 2  # backfill'de saatler arası bekleme
  ```
- [ ] `Settings` ana sınıfına `archive: ArchiveSettings` alanını ekle

---

## 3. Veritabanı — `archive_state` Tablosu

- [ ] `migrations/versions/0006_add_archive_state.py`:
  ```sql
  CREATE TABLE archive_state (
      table_name      VARCHAR(50)   NOT NULL,
      hour_bucket     TIMESTAMPTZ   NOT NULL,   -- 2026-05-02 12:00:00+00 (UTC, truncated to hour)
      status          VARCHAR(20)   NOT NULL,   -- pending|exported|uploaded|verified|cleaned|failed
      row_count       BIGINT,
      file_size_bytes BIGINT,
      sha256          VARCHAR(64),
      b2_path         TEXT,
      exported_at     TIMESTAMPTZ,
      uploaded_at     TIMESTAMPTZ,
      verified_at     TIMESTAMPTZ,
      cleaned_at      TIMESTAMPTZ,
      error           TEXT,
      retry_count     SMALLINT NOT NULL DEFAULT 0,
      PRIMARY KEY (table_name, hour_bucket)
  );
  CREATE INDEX ON archive_state (table_name, status, hour_bucket);
  ```
  - `retry_count`: kaç kez başarısız oldu, monitoring için
- [ ] `src/infrastructure/database/models.py`'de `ArchiveStateDB` ORM modeli ekle
- [ ] `alembic upgrade head` ile dev DB'ye uygula

---

## 4. Python Modülleri — `src/scripts/archive/`

### 4a. Temel yardımcılar

- [ ] `__init__.py`
- [ ] `config.py`
  - `local_path_for(table, hour_bucket) -> Path`
  - `b2_path_for(table, hour_bucket) -> str`
    → `segment_traffic/year=2026/month=05/day=02/hour=12/segment_traffic_2026-05-02_12`
- [ ] `state.py` — `archive_state` async CRUD:
  - `get(session, table, hour) -> ArchiveStateDB | None`
  - `mark_pending / exported / uploaded / verified / cleaned`
  - `mark_failed(session, table, hour, error)` → status='failed', retry_count++
  - `list_pending_hours(session, table, before) -> list[datetime]`
    → `status IN ('pending','failed')` veya hiç kaydı yok ama DB'de veri var
  - `list_verified_unclean(session, table, before) -> list[datetime]`
  - `oldest_unarchived_hour(session, table) -> datetime | None`
    → `segment_traffic`'teki en eski `collected_at`'i saat'e truncate et
- [ ] `checksum.py`
  - `sha256_file(path) -> str`
  - `write_checksum_file(parquet_path) -> Path`  (→ `.sha256` dosyası)

### 4b. İş mantığı

- [ ] `exporter.py` — `export_segment_traffic(session, hour_bucket, dest_path) -> ExportResult`
  - `yield_per(5000)` ile chunk okuma (bellek spike yok)
  - `pyarrow.parquet.ParquetWriter` (snappy, row_group=100k)
  - 0-row durumu: dosya yine yazılır (boş schema ile), `ExportResult.row_count=0`, log.warning
- [ ] `uploader.py`
  - `upload_file(local_path, b2_path, settings) -> None`
    → rclone subprocess, 3x exponential backoff (2s, 4s, 8s)
    → timeout: 5 dakika/dosya
  - `verify_remote(b2_path, expected_size, expected_sha256, settings) -> bool`
    → `rclone lsjson --hash SHA256 <b2_path>`
    → boyut + sha256 karşılaştır, ikisi de eşleşmeli
  - `delete_local(*paths)` — yalnızca verify sonrası çağrılır
- [ ] `manifest.py`
  - `build_hourly_manifest(hour_bucket, row_count, sha256, file_size, schema_version) -> dict`
  - `build_daily_manifest(session, date) -> dict`
    → 24 saati tara, eksik/failed varsa `status: partial`
    → `{date, table, hours_complete, hours_missing, files, row_count_total, status}`
  - `upload_manifest(data, b2_path, settings)`
- [ ] `cleanup.py`
  - `delete_archived_rows(session, table, hour_bucket) -> int`
    → **Ön koşul**: `archive_state.status == 'verified'` — değilse `RuntimeError` fırlat
    → `DELETE FROM segment_traffic WHERE collected_at >= bucket AND collected_at < bucket + interval '1 hour'`
    → Transaction içinde: DELETE + state → `cleaned` (atomik)
    → Silinen satır sayısını döner (log için)

### 4c. Entry point'ler

- [ ] `pipeline.py` — tek bir saati uçtan uca işleyen `archive_one_hour(session, settings, hour_bucket)`:
  ```
  get_or_create state (pending) →
  export → mark_exported →
  checksum → upload parquet + sha256 + manifest → mark_uploaded →
  verify → mark_verified →
  delete_local (geçici dosyalar)
  ```
  - Her exception'da: `mark_failed(error)` → exception'ı re-raise et
  - Bu fonksiyon hem ARQ job hem CLI hem de backfill tarafından çağrılır

- [ ] `backfill.py` — CLI entry point (tek seferlik büyük veri taşıma):
  ```
  python -m src.scripts.archive.backfill \
    --from 2026-01-01T00:00:00Z \
    --to   2026-05-01T23:00:00Z \
    --batch-size 24 \
    --delay-seconds 2 \
    --dry-run          # (opsiyonel) sadece kaç saat var say, export yapma
  ```
  - `archive_state`'i kontrol et: `verified|cleaned` olanları atla
  - En eskiden başla, `--batch-size` kadar işle, aralarında `--delay-seconds` bekle
  - Progress: `[12/247] 2026-01-15T12:00:00Z → verified (14.2 MB, 42800 rows)`
  - İnterrupt-safe: Ctrl+C'de mevcut saat tamamlanır, yarım bırakılmaz

---

## 5. ARQ Job'ları — `src/services/archive_worker.py`

### `archive_segment_traffic(ctx)` — her saat :10

Catch-up dahil tek iş fonksiyonu:

```
1. oldest_unarchived_hour() ile en eski işlenmemiş saati bul
2. Yoksa: sıradan çalışma → previous_hour = now - HOUR_LAG → işle
3. Varsa (catch-up): oldest_unarchived ile (now - HOUR_LAG) arasındaki saatleri topla
4. En eskiden başlayarak max MAX_CATCHUP_HOURS kadar işle (pipeline.archive_one_hour)
5. Her saat aralarında kısa bekleme (0.5s) — DB ve B2'ye nefes ver
6. Eğer bu run'da tüm backlog bitmezse: kalan bir sonraki :10'a kalır (otomatik)
```

- `ARCHIVE_ENABLED=false` ise log.info + return (feature flag)
- Her exception'da: `mark_failed`, log.error, ARQ'nun built-in retry'ına bırak

### `cleanup_archived_data(ctx)` — her saat :30

```
1. list_verified_unclean(before = now - RETENTION_HOURS)
2. Her saat için delete_archived_rows() çağır (ayrı transaction)
3. Log: "cleaned HH:MM saati, N satır silindi"
```

- Cleanup job, archive job'tan bağımsız — birbirini bloklayamaz
- `status != 'verified'` olan saatlere kesinlikle dokunulmaz

### `write_daily_manifest(ctx)` — her gece 00:20

```
1. Dün için build_daily_manifest()
2. partial ise log.error (alarm hook için)
3. Manifest'i B2'ye yükle: daily_manifests/YYYY-MM-DD.json
```

### `backup_schema_and_metadata(ctx)` — her pazar 03:00

```
1. pg_dump --schema-only → schema_YYYY-MM-DD.sql
2. traffic_locations, tunnel_segments, segment_geometry, model_registry → Parquet snapshot
3. B2'ye metadata/ ve schema/ yollarına yükle
```

---

## 6. Job Manager — `src/services/job_manager.py`

- [ ] `archive_worker.py`'deki fonksiyonları import et
- [ ] `JOB_REGISTRY`'e ekle:
  ```python
  cron(archive_segment_traffic,      minute=10),
  cron(cleanup_archived_data,        minute=30),
  cron(write_daily_manifest,         hour=0,  minute=20),
  cron(backup_schema_and_metadata,   hour=3,  minute=0, weekday=6),
  ```
- [ ] `UnifiedWorkerSettings.functions` listesine ekle

---

## 7. Test ve Doğrulama

- [ ] **Birim testler** (DB gerektirmez):
  - [ ] `checksum.py`: bilinen dosya için sha256 doğruluğu
  - [ ] `manifest.py`: `build_hourly_manifest` çıktı yapısı
  - [ ] `config.py`: `b2_path_for` ve `local_path_for` doğru path üretiyor mu
- [ ] **Entegrasyon testleri** (test bucket'ında):
  - [ ] Tek saat end-to-end: export → upload → verify → cleanup
  - [ ] Parquet `pyarrow.parquet.read_table` ile açılıyor mu
  - [ ] `archive_state` tüm transition'lardan sırasıyla geçiyor mu
  - [ ] Cleanup yalnızca `verified` saatleri siliyor, diğerlerine dokunmuyor
- [ ] **Hata senaryoları**:
  - [ ] B2 erişilemez → `failed`, DB'de hiçbir şey silinmedi
  - [ ] Checksum mismatch → `failed`, retry
  - [ ] Upload yarıda kesildi → verify fail → `failed`, local dosya silinmedi
  - [ ] Aynı saat 2 kez çalışırsa → 2.'si skip (idempotent)
  - [ ] Pi 6 saat kapalı kaldı → sistem açılınca sıralı catch-up, DB eksiksiz
- [ ] **Manuel kontrol**:
  ```bash
  rclone tree b2:traffic-archive/segment_traffic/year=2026/month=05/day=02/
  rclone lsjson --hash SHA256 b2:traffic-archive/segment_traffic/.../segment_traffic_2026-05-02_12.parquet
  ```
- [ ] **DR drill**: 1 saatlik Parquet indir → DB'ye geri yükle

---

## 8. Backfill (İlk Geçiş — Raspberry Pi Canlı Veri)

- [ ] Backfill öncesi: `ARCHIVE_ENABLED=false` yap (saatlik job çalışmasın, çakışmasın)
- [ ] Dry-run ile kaç saat var kontrol et:
  ```bash
  python -m src.scripts.archive.backfill --dry-run
  ```
- [ ] Backfill'i çalıştır (gece veya düşük trafikli saatte):
  ```bash
  python -m src.scripts.archive.backfill \
    --from <DB'deki en eski saat> \
    --to   <dün gece 23:00> \
    --batch-size 24 \
    --delay-seconds 2
  ```
- [ ] Tüm saatler `verified` olunca `ARCHIVE_ENABLED=true` yap
- [ ] İlk saatlik run'un catch-up gerektirmediğini doğrula

---

## 9. Geçiş (Migration) Planı

- [ ] **Deploy**: `ARCHIVE_ENABLED=false`, kod Raspberry'ye gönderilir, migration uygulanır
- [ ] **Backfill**: geçmiş veri B2'ye taşınır (Bölüm 8)
- [ ] **Hafta 0**: `ARCHIVE_ENABLED=true`, cleanup devre dışı — archiving çalışıyor ama DB'den silme yok
- [ ] **Hafta 1**: 7 gün üst üste `daily_manifests/*.json` → `status: complete` — izle
- [ ] **Hafta 2**: cleanup aktif et; DB'de en eski satır < 25 saat olduğunu gör
- [ ] **Hafta 4**: `scripts/backup.sh`'ı sil

---

## 10. Monitoring / Sağlık

- [ ] `archive_state` health SQL view:
  ```sql
  SELECT table_name, status, count(*), min(hour_bucket), max(hour_bucket)
  FROM archive_state
  WHERE hour_bucket > now() - interval '48 hours'
  GROUP BY 1, 2 ORDER BY 1, 2;
  ```
- [ ] `GET /api/v1/health` endpoint'ine archive özeti ekle (opsiyonel):
  - Son 24 saatte kaç saat `verified`, kaç `failed`
- [ ] `retry_count > 3` olan saatler için `log.error` → ileride alarm hook'u

---

## 11. Belgeleme

- [ ] `CLAUDE.md`'ye "Archive" bölümü ekle: ARQ job listesi, B2 layout, retention, backfill komutu
- [ ] `.env.example`'da `ARCHIVE_*` alanlarına açıklama yorumu
- [ ] `docs/restore-from-b2.md` (opsiyonel): 1 saatlik veriyi nasıl geri yükleriz

---

## Tamamlanma Kriteri (DoD)

- [ ] 7 gün üst üste `daily_manifests/YYYY-MM-DD.json` → `status: complete`, `hours: 24`
- [ ] `segment_traffic`'te en eski satır < 25 saat
- [ ] B2'den örnek Parquet indirilip `pyarrow` ile okunuyor, checksum doğrulanıyor
- [ ] Pi simüle edilmiş 6 saatlik kapalılık sonrası catch-up tamamlandı, veri kaybı yok
- [ ] Restore prosedürü en az bir kez başarıyla çalıştırılmış
- [ ] Eski `scripts/backup.sh` silinmiş
