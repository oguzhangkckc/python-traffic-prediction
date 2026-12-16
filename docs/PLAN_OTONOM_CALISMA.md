# Otonom Çalışma Planı — İstanbul Trafik Tahmin Sistemi

> **Amaç:** Sistem hiçbir elle müdahale olmadan aylarca çalışabilmeli: canlı veriyi düzenli
> toplamalı ve saklamalı, yıllık/aylık değişen verileri (tatiller, modeller, segment eşlemeleri)
> kendisi güncellemeli, bir şey bozulduğunda **sessiz kalmayıp haber vermeli** ve mümkünse
> kendini toparlamalı.
>
> Bu dosya yerel Claude Code tarafından uygulanmak, ayrı bir reviewer (Claude) tarafından
> denetlenmek üzere yazılmıştır.

---

## 0. Claude Code için çalışma kuralları (önce bunu oku)

### 0.1 Akış
1. Fazları **sırayla** uygula. Bir fazın tüm kabul kriterleri sağlanmadan sonrakine geçme.
2. Her faz için `main`'den yeni bir branch aç: `faz-<N>-<kisa-ad>` (örn. `faz-1-alarm`).
   Önceki faz henüz merge edilmediyse onun branch'inin üzerine aç ve bunu Faz Raporu'nda yaz.
3. Faz bitince:
   - Bu dosyadaki ilgili kutucukları `[x]` yap.
   - Dosyanın sonundaki **Faz Raporları** bölümüne şablona göre rapor ekle (komut çıktılarıyla).
   - Commit mesajı: `faz-<N>: <özet>` (gerekirse birden fazla commit, hepsi `faz-<N>:` önekli).
   - Branch'i push et, `main`'e PR aç (başlık: `Faz <N> — <ad>`).
   - Kullanıcıya **"Faz N review'a hazır: <branch/PR linki>"** de ve **DUR**. Reviewer onayı
     gelmeden merge etme ve bir sonraki faza başlama.
4. Reviewer bulgularını düzelt, aynı branch'e push et, raporun altına "Review düzeltmeleri"
   alt başlığı ekle.
5. `main`'e merge = otomatik deploy (GitHub Actions → RPi). Merge'den sonra 24 saat canlıda
   gözlem yapılır; sorun yoksa sonraki faz.

### 0.2 Mühendislik kuralları
- Projenin mevcut düzenine uy: Clean Architecture katmanları, Türkçe log/yorum, async SQLAlchemy,
  job'lar `src/services/job_manager.py` içindeki `JOB_REGISTRY` üzerinden.
- **Şema değişikliği sadece `migrations/versions/` altına**, idempotent (`IF NOT EXISTS`,
  `if_not_exists => TRUE`, guard'lı). `docker/init.sql`'e dokunma. Yeni ORM modelini
  `src/infrastructure/database/models.py`'ye ekle (`src.scripts.migrate` eksik tablo kontrolü
  ORM metadata'sına bakıyor).
- Yeni bağımlılık → `requirements.txt` (alt sınır) **ve** `constraints.txt` (tam pin).
- Yeni davranışlar env ile kapatılabilir olsun (feature flag), varsayılan güvenli olsun.
  Tüm yeni env değişkenlerini `.env.example`'a açıklamasıyla ekle. `.env.example` her fazda
  o fazın değişkenleriyle büyür; Faz 7 sonunda mevcut tüm değişkenler (`DB_*`, `REDIS_*`,
  `TKM_*`, `ARCHIVE_*`, `ADMIN_*`, `PREDICTION_*` …) sır içermeyen örneklerle listelenmiş olur.
- Sır (token, şifre) asla repoya girmez.
- Arşiv güvenlik prensipleri (`TODO.md` başı) **değiştirilemez**; Faz 4 bunları güçlendirir.
- Her faz testleriyle gelir: DB gerektirmeyen birim testleri `tests/unit/`, DB gerektirenler
  `tests/integration/` (dev compose ile; `pytest -m integration`). Çalıştır:
  `pytest tests/unit -q` ve değişen dosyalarda `ruff check`.
- Ruff: mevcut borç ayrı iş. Faz 1'den itibaren yazılan/değiştirilen kodda
  `ruff check --select F,E9,B <dosyalar>` temiz olmalı; komutun çıktısı faz raporuna girer.
- Raspberry Pi kısıtları: worker `mem_limit: 1536m`, api `1g`. Ağır işleri buna göre tasarla
  (parça parça işleme, akış halinde okuma).
- Zaman: DB'de her şey **UTC timestamptz**. Takvim özellikleri (saat, gün, tatil) **her zaman
  `Europe/Istanbul` yerel saatine çevrilerek** hesaplanır.
- `CLAUDE.md`'yi her fazın sonunda güncelle (yeni job'lar, env'ler, komutlar).

### 0.3 Faz Raporu şablonu
```
### Faz N — <ad>
- Branch / PR:
- Yapılanlar: (madde madde, dosya yollarıyla)
- Plandan sapmalar ve nedenleri:
- Yeni env değişkenleri:
- Migration'lar:
- Test çıktısı: (pytest özet satırı, ruff çıktısı)
- Kabul kriterleri kanıtı: (her kriter için komut + çıktı / log satırı)
- Canlıya alırken yapılacak tek seferlik işler (varsa):
- Açık kalan riskler:
```

---

## Faz özeti ve bağımlılıklar

| Faz | Ad | Neden önce | Bağımlılık |
|---|---|---|---|
| 0 | Hazırlık + hazır kodun eklenmesi | Temel | — |
| 1 | İzleme ve alarm | Sonraki her faz buraya rapor verecek; bugün hiçbir arıza fark edilmiyor | 0 |
| 2 | Otomatik takvim (tatil, arife, Ramazan) | Yılda bir elle güncelleme ihtiyacını kaldırır; bugün production'da tatil özelliği hep 0 | 0 |
| 3 | Canlı veriyi lokasyon tahminine bağlama | Bugün 12 lokasyon tahmini canlı veriyi hiç görmüyor | 1, 2 |
| 4 | Arşiv güvenliği | B2 bozulursa 10 günde veri sessizce siliniyor | 1 |
| 5 | Lokasyon modellerinin otomatik yeniden eğitimi | Modeller 2025 verisiyle bir kez eğitilmiş, hiç güncellenmiyor | 2, 3 |
| 6 | Tüm segmentler için tahmin (hazır modülü canlıya alma) | Ürünün asıl değeri; 12 nokta yerine ~12K segment | 1, 3 |
| 7 | Operasyon sertleştirme (token süreleri, sürüm pinleri, güvenlik) | Yıllık elle işleri kaldırır | 1 |
| 8 | 7 günlük müdahalesiz çalışma testi | Bitiş kriteri | hepsi |

---

## Faz 0 — Hazırlık ve hazır kodun eklenmesi

Reviewer tarafında yazılmış ve test edilmiş, **henüz hiçbir job'a/API'ye bağlanmamış** bir modül
var: `segment_forecast.patch` (bu planla birlikte verilir). İçeriği:
`src/segment_forecast/` (arşiv → 15 dk özet, profil, graf, özellikler, LightGBM, backtest,
çevrimdışı/canlı tahmin, sentetik veri üreticisi, CLI), `src/services/segment_forecast_worker.py`
(job fonksiyonları, bağlanmamış), migration `0015` (`segment_traffic_15m`,
`segment_forecast_metrics`), ORM modelleri, `SegmentForecastSettings`, `duckdb` + `holidays`
bağımlılıkları, 10 birim testi.

- [x] 0.1 `main`'den `faz-0-hazirlik` branch'i aç.
- [x] 0.2 Bu dosyayı repoya `docs/PLAN_OTONOM_CALISMA.md` olarak ekle.
- [x] 0.3 Patch'i uygula: `git apply --index segment_forecast.patch` (temiz uygulanmalı; uygulanmazsa
      çakışmayı çöz ve raporla).
- [x] 0.4 Bağımlılıkları kur (`pip install -r requirements.txt -c constraints.txt`) ve
      `pytest tests/unit -q` çalıştır → tamamı yeşil olmalı (mevcut testler + 10 yeni test).
- [x] 0.5 Dev ortamı: `cd docker && docker compose -f docker-compose.dev.yml up -d`, sonra
      `python -m src.scripts.migrate`. `0015` uygulanmalı; `\d segment_traffic_15m` hypertable
      olarak görünmeli; migration'ı ikinci kez çalıştırmak hata vermemeli.
- [x] 0.6 Uçtan uca deneme (sentetik veri):
      ```
      python -m src.segment_forecast.cli synth --out /tmp/synth --days 63 --segments 500
      python -m src.segment_forecast.cli ingest --archive-root /tmp/synth --from 2026-09-20 --to 2026-11-22 --store /tmp/synth_bins
      python -m src.segment_forecast.cli train --store /tmp/synth_bins --geometry /tmp/synth/segment_geometry.json --models-dir /tmp/synth_models --max-train-rows 300000 --learning-rate 0.1 --num-leaves 63 --horizons 15,60,360 --no-refit
      ```
      Rapor tablosu basılmalı (sentetik veride model MAE'si 15 dk'da persistence ve profilden düşük).
- [x] 0.7 Bu fazda davranış değişikliği **yok** (hiçbir job kaydedilmedi). Raporda bunu teyit et.

**Kabul kriterleri:** testler yeşil; migration iki kez çalışıyor; sentetik backtest raporu çıktısı
raporda; `python -m src.services.job_manager` çıktısı değişmemiş.

---

## Faz 1 — İzleme ve alarm

Bugün toplama durursa, TKM API değişirse, B2 yüklemesi bozulursa kimse haberdar olmuyor.
`/api/v1/health` yalnızca DB/Redis bağlantısına bakıyor. Bu faz bunu düzeltir; sonraki fazlar
kendi kontrollerini bu altyapıya ekler.

### 1.1 Bildirim katmanı — `src/infrastructure/notify/`
- [x] `Notifier` arayüzü + iki uygulama:
  - **Telegram** (birincil): `NOTIFY_TELEGRAM_BOT_TOKEN`, `NOTIFY_TELEGRAM_CHAT_ID`. httpx ile
    `sendMessage`, 10 sn timeout, 3 deneme.
  - **E-posta** (opsiyonel): `NOTIFY_SMTP_HOST/PORT/USER/PASSWORD/FROM/TO`.
  - Hiçbiri tanımlı değilse no-op + açılışta tek seferlik `logger.warning`.
- [x] Seviyeler: `info`, `warning`, `critical`. Mesaj formatı: emoji + başlık + kısa detay +
      ilk görülme zamanı (İstanbul saati).
- [x] **Tekrar bastırma:** aynı `alert_key` için Redis'te `alert:state:{key}` tutulur;
      `warning` en fazla 6 saatte bir, `critical` en fazla 1 saatte bir tekrar gönderilir.
- [x] **Düzelme mesajı:** daha önce açık olan bir alarm koşulu düzeldiğinde
      "✅ düzeldi (süre: X dk)" mesajı gönderilir ve state silinir.
- [x] `NOTIFY_ENABLED=true|false` ana anahtarı.

### 1.2 Job sağlık kaydı (heartbeat)
- [x] `JobDefinition`'a `max_silence: timedelta` alanı ekle (örn. `collect_segment_traffic`: 10 dk,
      `archive_segment_traffic`: 3 saat, `generate_predictions`: 2 saat, günlük job'lar: 26 saat,
      haftalık: 8 gün).
- [x] `JOB_REGISTRY`'deki her fonksiyonu saran bir decorator (`functools.wraps` zorunlu: ARQ job
      ve cron adını `__qualname__`'den türetir; ad değişirse cron kayıtları ve Redis'teki job
      kimlikleri değişir — `python -m src.services.job_manager` çıktısı aynı adları göstermeli): başarıda
      `job:last_ok:{name}` (ISO zaman + süre), hatada `job:last_err:{name}` (zaman + kısa hata)
      Redis'e yazar; exception'ı yutmaz (ARQ davranışı korunur). Mevcut job'lar içeride hatayı
      yakalayıp `return` ediyor (`collect_segment_traffic` gibi): bunlar başarısızlıkta
      **exception fırlatacak ya da açıkça `False` dönecek** şekilde düzenlenmeli ki decorator
      başarısızlığı görebilsin.

### 1.3 `monitor_system` job'u (her 5 dk)
Yeni dosya `src/services/monitor_worker.py`. Her kontrol bağımsız (biri hata verirse diğerleri
çalışır), sonuçlar `alert_key` ile bildirim katmanına gider.
- [x] **Veri tazeliği:** `max(segment_traffic.collected_at)` 10 dk'dan eskiyse `critical`
      (`data_stale`).
- [x] **Donmuş TKM verisi:** `max(data_date)` son 20 dk'dır değişmiyorsa `warning`
      (`tkm_frozen`) — API cevap veriyor ama veri güncellenmiyor durumu.
- [x] **Format değişikliği / kayıt düşüşü:** `collect_segment_traffic` her çalıştırmada kayıt
      sayısını ve atlanan (parse edilemeyen) kayıt sayısını Redis'e yazsın
      (`tkm:last_count`, `tkm:last_skipped`). Kayıt sayısı son 24 saatin medyanının %50'sinin
      altına düşerse veya atlanan oranı > %5 ise `critical` (`tkm_schema`).
- [x] **Job heartbeat:** her job için `now - last_ok > max_silence` ise `warning`; 2×'i aşarsa
      `critical` (`job_stale:{name}`).
- [x] **Arşiv:** `archive_state`'te `failed` sayısı > 0 → `warning`; en eski arşivlenmemiş saat
      6 saatten eski → `warning`, 72 saatten eski → `critical` (`archive_backlog`);
      `retry_count > 3` olan saat → `critical`.
- [x] **Disk:** `shutil.disk_usage('/var/lib/traffic-archive')` ve
      `pg_database_size(current_database())` + DB volume kullanımı; %80 → `warning`,
      %90 → `critical` (`disk`).
- [x] **Tahmin tazeliği:** `predictions` tablosunda son `created_at` 2 saatten eskiyse `warning`.
- [x] **Sır son kullanma tarihleri:** `SECRET_EXPIRY_<AD>=YYYY-MM-DD` biçimindeki tüm env'leri
      oku (örn. `SECRET_EXPIRY_GHCR_PAT`, `SECRET_EXPIRY_B2_KEY`); 30 gün kala `warning`,
      7 gün kala `critical`.

### 1.4 Dış "ölü adam anahtarı" (zorunlu)
Pi tamamen kapanırsa ya da worker ölürse içeriden alarm gönderilemez.
- [x] `HEALTHCHECK_PING_URL` env'i (healthchecks.io ücretsiz plan önerilir). `monitor_system`
      her başarılı turda bu URL'ye GET atar; `critical` alarm varken `<url>/fail` atar.
- [x] `docs/ops.md`'ye kurulum adımlarını yaz: healthchecks.io'da 5 dk periyot / 15 dk tolerans,
      Telegram entegrasyonu. Ayrıca UptimeRobot (ücretsiz) ile
      `https://traffic.oguzhangokcekoca.com/api/v1/health` HTTP + SSL sertifika süresi takibi.

### 1.5 Günlük özet (her gün 09:00 İstanbul = 06:00 UTC)
- [x] Telegram'a tek mesaj: son 24 saatte toplanan snapshot sayısı ve kapsama (%), arşivlenen
      saat / eksik saat, disk kullanımı, açık alarmlar, (Faz 5/6'dan sonra) dünkü tahmin doğruluğu.

### 1.6 `/api/v1/health` genişletme (geriye uyumlu)
- [x] Mevcut alanlar aynen kalsın; ekle: `data_age_seconds`, `archive_backlog_hours`,
      `open_alerts` (sayı), `jobs` (ad → son başarı zamanı). Veri 10 dk'dan eskiyse
      `status="degraded"`. Sorgular hafif olmalı (Redis'ten oku, monitor job'u yazsın).

### 1.7 Testler
- [x] Birim: tekrar bastırma ve düzelme mantığı (sahte saat), her kontrolün eşik mantığı
      (fixture verisiyle), bildirim kanalı yokken no-op.
- [x] Entegrasyon (dev): toplayıcıyı durdur (`TKM_BASE_URL`'i geçersiz yap) → 15 dk içinde
      `data_stale` alarmı; geri al → düzelme mesajı. Yerelde 6379 başka bir projenin Redis'iyle
      dolu olabilir: dev Redis'i `docker/docker-compose.dev.redis6380.yml` override'ıyla 6380'de
      aç ve `REDIS_PORT=6380` ile çalıştır; o container'a dokunma.

**Kabul kriterleri:** yukarıdaki entegrasyon senaryosunun log/mesaj kanıtı; aynı alarm 1 saat
içinde tekrar gönderilmiyor; env yokken sistem hatasız çalışıyor; health endpoint yeni alanları
dönüyor ve eski istemciler bozulmuyor.

---

## Faz 2 — Otomatik takvim (tatil, arife, Ramazan, elle istisnalar)

Bugün `tr_holidays_official_and_religious.csv` yalnızca 2025'i kapsıyor ve `.dockerignore`
`datasets_for_preprocessing/`'i dışladığı için production'da `is_holiday()` **her zaman False**.

- [x] 2.1 `src/data/preprocessors/holiday_calendar.py`'yi yeniden yaz — **tek takvim kaynağı**:
  - Resmi tatiller `holidays.Turkey(years=...)` ile istenen her yıl için tembel (lazy) hesaplanır
    ve cache'lenir (yıl bazında). Dini bayramlar paket tarafından Hicri takvimden hesaplanıyor;
    2028, 2030, 2035 gibi yıllar da çalışıyor (reviewer doğruladı).
  - Arife: Ramazan ve Kurban Bayramı'nın ilk gününden bir önceki gün + 28 Ekim → `is_half_day`.
  - Ramazan ayı: Ramazan Bayramı'nın ilk gününden önceki 30 gün → `is_ramadan`
    (±1 gün hata kabul edilebilir; iftar saati trafiği değiştirir).
  - API:
    - `is_official_holiday(d)`, `is_half_day(d)`, `is_ramadan(d)`, `day_info(d) -> DayInfo`
    - **`is_holiday(d)` geriye uyumluluk için = resmi tatil ∪ arife** (eski CSV arife günlerini de
      `TATİL=1` sayıyordu; mevcut modellerin eğitim anlamı korunur).
  - Gün hesabı her zaman **İstanbul yerel tarihi**: `datetime` tz'li gelirse önce
    `Europe/Istanbul`'a çevir.
- [x] 2.2 `src/segment_forecast/calendar.py` kendi tatil listesini tutmasın; `holiday_calendar`'ı
      kullansın (gömülü 2025–2027 listesi yalnızca paket import edilemezse yedek olarak kalabilir).
- [x] 2.3 **Elle istisnalar (opsiyonel, deploy gerektirmez):** migration ile
      `calendar_overrides(date DATE PK, kind VARCHAR(20) CHECK IN ('holiday','half_day','workday'), note TEXT, created_at)`.
      Admin API: `GET/POST/DELETE /api/v1/admin/calendar-overrides` (mevcut JWT korumasıyla) ve
      admin panelde basit bir liste/form. Takvim bu tabloyu 1 saatlik cache ile okur; istisna
      paket sonucunun önüne geçer. (Hükümetin sonradan ilan ettiği köprü günleri / idari izinler için.
      Sistem bu tablo boşken de tam çalışır.)
- [x] 2.4 `monitor_system`'e kontrol: önümüzdeki yıl için paket hiç dini bayram dönmüyorsa
      `warning` ("holidays paketi güncellenmeli").
- [x] 2.5 Eğitim scriptleri (`preprocess_locations.py`, `train_model.py`, notebook'lar dışındaki her
      yer) aynı modülü kullansın; CSV yalnızca notebook'lar için kalabilir.
- [x] 2.6 Testler: 2026 bilinen tarihleri (20–22 Mart, 27–30 Mayıs, 29 Ekim), 2026 arifeleri
      (19 Mart, 26 Mayıs, 28 Ekim), 2028 ve 2035 için boş olmayan bayram listesi, override önceliği,
      tz'li UTC `datetime` → yerel tarih dönüşümü (örn. `2026-10-28T22:30Z` → 29 Ekim tatil).

**Kabul kriterleri:** Docker imajı içinde (`docker run ... python -c "from src.data.preprocessors.holiday_calendar import is_holiday; ..."`)
2026-10-29 için True dönüyor; testler yeşil; CSV olmadan çalışıyor.

---

## Faz 3 — Canlı veriyi 12 lokasyon tahminine bağlama

**Bugünkü durum (kritik):** `traffic_measurements`'a yalnızca `seed_data.py` (2025 CSV) yazıyor.
`PredictionService` son 168 saatte gerçek ölçüm bulamayınca **kendi önceki tahminlerini** lag
geçmişi olarak kullanıyor (`prediction_service.py` ~91. satır). Sitedeki "Tahmin" modu canlı
trafikten bağımsız. Ayrıca lokasyon → segment eşlemesi sabit kodlu ve 12 lokasyonun yalnızca
4'ü için var (`src/api/v1/routes/traffic.py` → `LOCATION_SEGMENT_MAP`).

**Ek bulgu (doğrula, test yaz):** Eğitimde saat özellikleri CSV'deki **yerel** saatten
(`df.index.hour`), canlı tahminde ise `datetime.now(UTC)`'den türetilen hedef zamanın **UTC**
saatinden (`make_prediction_row` → `ts.hour`) hesaplanıyor gibi görünüyor. Doğruysa canlı tahminler
3 saat kaymış saat özelliğiyle üretiliyor. Seed edilen naive zamanların DB'de nasıl yorumlandığını
da kontrol et.

- [ ] 3.1 **15 dk özet job'unu bağla** (patch'ten): `aggregate_segment_bins` →
      `JOB_REGISTRY` (dakika `{1,16,31,46}`, `max_silence` 30 dk), worker startup'ta son 6 saatlik
      catch-up (`segment_forecast_startup` içindeki aggregate kısmı). Dev'de Postgres'e karşı
      SQL'in çalıştığını ve DuckDB tarafıyla aynı sonucu verdiğini bir entegrasyon testiyle doğrula
      (aynı ham satırlar → aynı medyan/sınıf).
- [ ] 3.2 **Eşlemeyi DB'ye taşı:** migration ile `traffic_locations`'a
      `segment_ids INTEGER[]`, `segment_bearing REAL`, `mapping_updated_at TIMESTAMPTZ`.
  - Mevcut 4 eşlemeyi migration'da yaz.
  - Kalan 8 lokasyon için `src/scripts/find_nearest_segments.py`'yi genişlet: her lokasyon için
    ±200 m içindeki aday segmentleri, yön açısı (bearing) ve son 24 saatlik ortalama hızlarıyla
    listeleyen bir tablo bas. **Gidiş/dönüş yönü tek seferlik kullanıcı onayı gerektirir:**
    Faz Raporu'na aday tabloyu koy, kullanıcı onayladıktan sonra seçilenleri migration'a yaz.
    (Bu, planın tek elle adımıdır ve bir kez yapılır.)
  - `LOCATION_SEGMENT_MAP` kullanan her yer (`traffic.py`, `predictions.py` /comparison)
    DB'den okusun (process içi cache, 10 dk).
- [ ] 3.3 **Eşlemenin kendini koruması:** `sync_location_segments` job'u (haftalık geometri
      senkronundan 30 dk sonra + günlük 05:00): her lokasyonun segmentleri `segment_geometry`'de var mı
      ve son 24 saatte verisi var mı? Yoksa saklı `segment_bearing` ile ±45° uyumlu, en yakın
      (≤ 200 m) veri gelen segmente yeniden eşle, `mapping_updated_at`'i güncelle ve
      **`warning` alarmı gönder** (eski → yeni ID). Uygun aday yoksa eşlemeyi silme, `critical` gönder.
- [ ] 3.4 **Saatlik lokasyon ölçümü:** `materialize_location_measurements` job'u (her saat :05):
      bir önceki tam saatin 4 bin'i için, lokasyonun segmentlerinin hız medyanlarının ortalaması →
      `traffic_measurements` upsert (`time` = saat başı UTC, `source='tkm_segment'`,
      `direction` mevcut etiketlerle, `vehicle_count` NULL). Saatteki geçerli bin < 2 ise yazma.
      Startup'ta son 48 saat için catch-up.
- [ ] 3.5 **Geçmişi doldurma (backfill) CLI:**
      `python -m src.scripts.backfill_location_measurements --from 2026-06-01 [--to ...]`
      — kaynak: 15 dk bin deposu (`SEGFC_BINS_DIR`, Faz 0'daki `ingest`/`ingest-b2` ile
      arşivden üretilir), yoksa `segment_traffic_15m`. Idempotent. Faz 5'in eğitim verisi buradan gelir.
- [ ] 3.6 **`PredictionService` düzeltmesi:**
  - Tahminlerin lag geçmişi olarak kullanıldığı dal **kaldırılsın**. Kaynak yalnızca
    `traffic_measurements` (gerçek ölçüm).
  - Son gerçek ölçüm `PREDICTION_MAX_DATA_AGE_HOURS` (varsayılan 3) saatten eskiyse: yine üret
    ama profil/seasonal fallback ile, `confidence` düşük (örn. 0.3) ve API'de
    `degraded: true` alanıyla; `monitor_system` bunu `warning` olarak raporlasın.
  - `fill_gap.py` artık kullanılmıyor → başına deprecation notu ekle (silme).
- [ ] 3.7 **Saat dilimi düzeltmesi:** `TrafficFeatureEngineer` hem `prepare_dataframe` hem
      `make_prediction_row` içinde takvim özelliklerini (saat, haftanın günü, ay, gün, seasonal_mean
      anahtarı) tz'li zamanı `Europe/Istanbul`'a çevirip hesaplasın; naive zaman gelirse yerel kabul
      etsin (eski CSV ile uyum). Birim testi: aynı an için UTC tz'li ve yerel naive girişin aynı
      özellik satırını ürettiğini doğrula. (Mevcut modeller yerel saatle eğitildiği için bu düzeltme
      onları bozmaz, düzeltir.)
- [ ] 3.8 **Kaynak farkı notu:** mevcut 12 model İBB dedektör hızlarıyla eğitildi; canlı veri TKM
      segment hızı. Son 7 günün TKM saatlik ortalamalarını modellerin `seasonal_mean`'iyle karşılaştıran
      kısa bir tablo rapora koy (lokasyon başına ortalama fark km/h). Asıl çözüm Faz 5 (yeniden eğitim).

**Kabul kriterleri:** dev'de birkaç saat sonra 12 lokasyonun hepsi (eşleme onaylananlar) için
saatlik `traffic_measurements` satırları oluşuyor; tahmin logunda "gerçek ölçüm kullanıldı" satırı;
`grep -n "get_predictions_for_time_range" src/services/prediction_service.py` lag amaçlı kullanım
göstermiyor; /comparison DB eşlemesiyle çalışıyor; eşleme kaybı simülasyonunda (bir segment ID'yi
geometriden sil) yeniden eşleme + alarm oluşuyor.

---

## Faz 4 — Arşiv güvenliği: veri asla sessizce silinmesin

**Bugünkü risk:** `segment_traffic` üzerindeki native 10 günlük retention (migration 0012) arşivden
bağımsız siliyor. B2 10 gün çalışmazsa (anahtar süresi, kota, MTU sorunu) ham veri kalıcı kaybolur.

- [ ] 4.1 **Koşullu yedek silme:** native policy'yi kaldıran migration
      (`remove_retention_policy('segment_traffic', if_exists => TRUE)`) + yerine
      `enforce_retention_backstop` job'u (her saat :40):
  - `ARCHIVE_BACKSTOP_DAYS` (varsayılan 10) günden eski saatler için: saat `verified/cleaned` ise
    **veya** yerel parquet export'u diskte duruyor ve sha256'sı `archive_state` ile uyuşuyorsa
    → silinebilir (drop_chunks / satır DELETE, mevcut `cleanup.py` mantığı).
  - Değilse **silme**, `critical` alarm.
  - **Acil durum:** disk kullanımı `ARCHIVE_EMERGENCY_DISK_PCT`'yi (varsayılan 90) aşarsa:
    önce o saatleri yerel parquet'e export etmeyi dene (mevcut `exporter`), başarılıysa sil;
    export da yapılamıyorsa en eski saati sil ve `critical` alarmda hangi saatin kaybolduğunu yaz.
- [ ] 4.2 Upload/verify başarısız olduğunda yerel parquet'in silinmediğini doğrulayan test yaz;
      retry yolunun DB'den yeniden export etmek yerine **önce mevcut yerel dosyayı** kullanmasını sağla
      (DB'deki satırlar o sırada silinmiş olabilir).
- [ ] 4.3 Faz 1 arşiv kontrollerini bu yeni durumlara göre bağla (backlog yaşı, `failed`,
      `retry_count > 3`, rclone çıktısında auth/kota hatası kalıbı → `critical`).
- [ ] 4.4 **Haftalık geri yükleme tatbikatı** (`restore_drill`, Pazar 04:00): rastgele bir `verified`
      saati B2'den indir, sha256 + satır sayısını `archive_state` ile karşılaştır, `pyarrow` ile oku;
      uyuşmazlıkta `critical`. (TODO.md'deki "DR drill" maddesini karşılar.)
- [ ] 4.5 `backup_schema_metadata`'yı genişlet: `traffic_locations`, `model_registry`,
      `weather_data`, `calendar_overrides`, `traffic_measurements` (yalnızca `source='tkm_segment'`)
      tabloları da haftalık parquet olarak B2'ye.

**Kabul kriterleri:** testlerde: arşiv başarısızken 10 günü geçen saat silinmiyor; yerel export
varken siliniyor; disk acil durumu yolu; migration idempotent. Dev'de `restore_drill` bir kez
başarıyla çalışmış.

---

## Faz 5 — Lokasyon modellerinin otomatik yeniden eğitimi

Modeller 2025 dedektör verisiyle bir kez eğitilip imaja gömülmüş; hiçbir zaman güncellenmiyor ve
canlı doğrulukları ölçülmüyor.

- [ ] 5.1 **DB'den eğitim:** `train_model.py`'ye `--source db` (varsayılan) ekle: veri
      `traffic_measurements` (`source='tkm_segment'`), hava Open-Meteo Archive (mevcut
      `preprocess_locations.py` fonksiyonları, `weather_cache` ile), takvim Faz 2 modülünden.
      `--source csv` eski yol olarak kalsın.
- [ ] 5.2 **Model deposu kalıcı volume'de:** prod'da `MODELS_DIR=/var/lib/traffic-archive/models`
      (worker ve api için; api'ye volume'ü salt okunur bağla). `model_loader` önce bu dizine, yoksa
      imajdaki `models_saved/`'e baksın. Aktif sürüm `model_registry.is_active`'ten okunsun;
      process cache'i registry'deki sürüm değişince yenilensin (restart gerekmesin).
- [ ] 5.3 **`retrain_location_models` job'u** (haftalık, Pazar 02:00 UTC, `max_silence` 8 gün):
  - Lokasyonda ≥ 28 günlük `tkm_segment` verisi yoksa atla (rapora yaz).
  - Challenger: son 7 gün hariç eğit; son 7 gün üzerinde canlıdaki gibi **recursive** 1h ve 24h
    MAE hesapla; champion'ı aynı pencerede değerlendir (champion CSV ile eğitilmişse karşılaştırma
    yine aynı TKM verisi üzerinde yapılır).
  - Challenger MAE'si champion'dan en az %2 iyiyse (ve seasonal baseline'dan kötü değilse) tüm
    veriyle yeniden eğit, kaydet, registry'de aktif yap. Değilse champion kalır.
  - Lokasyon başına son 3 sürüm saklanır; `python -m src.scripts.rollback_model --location X`
    CLI'si önceki sürüme döner.
  - Sonuç özeti Telegram'a (`info`), hata `warning`; 2 hafta üst üste başarısızlık `critical`.
- [ ] 5.4 **Canlı doğruluk:** yeni tablo `location_forecast_metrics (date, location_id, horizon_hours, n, mae_kmh, model_version)`;
      günlük job dünkü 1h/6h/24h tahminlerini gerçekleşenle karşılaştırır. Günlük özete eklenir;
      7 günlük MAE önceki 4 haftanın ortalamasından %25 kötüleşirse `warning`.
- [ ] 5.5 Bellek/süre: 12 lokasyon × birkaç bin satır küçük; job worker içinde sırayla çalışabilir.
      Süreyi raporla.

**Kabul kriterleri:** dev'de backfill edilmiş veriyle job champion/challenger kararını doğru veriyor
(sahte modellerle birim testi + gerçek koşu logu); yeni sürüm restart olmadan kullanılıyor;
rollback çalışıyor; metrik tablosu doluyor.

---

## Faz 6 — Tüm segmentler için tahmin (hazır modülü canlıya alma)

Patch'teki `src/segment_forecast/` modülü ~12K segmentin her biri için 15 dk – 24 saat ufuklarında
hız + TKM yoğunluk sınıfı (1–4) tahmini üretir. Ufuk başına global LightGBM (direct, recursive
değil), zaman sızıntısı olmayan profil ve özellikler, persistence + profil baseline'larına karşı
backtest raporu. Worker job fonksiyonları `src/services/segment_forecast_worker.py`'de hazır.

- [ ] 6.1 **İlk eğitim (gerçek veriyle):** RAM ≥ 8 GB bir makinede:
      ```
      python -m src.segment_forecast.cli ingest-b2 --from <arşivin ilk günü> --store /data/segment_bins
      python -m src.segment_forecast.cli export-geometry --out /data/segment_geometry.json
      python -m src.segment_forecast.cli train --store /data/segment_bins --geometry /data/segment_geometry.json --models-dir /data/segfc_models
      ```
      `report.md`'yi Faz Raporu'na **aynen** koy (reviewer gerçek doğruluğu buradan değerlendirecek;
      gerekirse hiperparametre/özellik ayarı istenecek). Bin deposu ve artefaktı Pi'deki
      `traffic_archive` volume'üne kopyala (`/var/lib/traffic-archive/segment_bins`,
      `/var/lib/traffic-archive/segment_forecast/models`).
- [ ] 6.2 **Compose:** worker'a `SEGFC_ARTIFACTS_DIR`, `SEGFC_BINS_DIR`, `SEGFC_GEOMETRY_PATH`
      (hepsi volume altında). API yalnızca Redis okur.
- [ ] 6.3 **Job'ları bağla:** `generate_segment_forecasts` (`{3,18,33,48}`, max_silence 45 dk),
      `evaluate_segment_forecasts` (her saat :52), `export_daily_segment_bins` (00:40 UTC),
      `refresh_segment_profile` (Pazartesi 02:40 UTC), startup'ta `segment_forecast_startup`.
      Model artefaktı yoksa job'lar sessizce atlamalı (bu zaten böyle yazıldı) ama `monitor_system`
      "segment modeli yok" `warning`'i versin.
- [ ] 6.4 **API:** `src/api/v1/routes/segment_forecast.py`, `main.py`'de include:
  - `GET /api/v1/segments/forecast?horizon=60` → Redis `segfc:h:{dk}` (ham JSON geçir; yoksa 404;
    desteklenmeyen ufuk 422).
  - `GET /api/v1/segments/forecast/meta` → `segfc:meta`.
  - `GET /api/v1/segments/forecast/segment/{segment_id}` → `segfc:seg` hash'inden.
  - `GET /api/v1/segments/forecast/metrics?hours=24` → `segment_forecast_metrics`'ten ufuk bazında
    n-ağırlıklı MAE, sınıf doğruluğu, persistence MAE + `meta.backtest`.
- [ ] 6.5 **Frontend:** haritaya ufuk seçici (Şimdi · +15 dk · +30 dk · +1 sa · +2 sa · +3 sa · +6 sa ·
      +12 sa · +24 sa). Seçilen ufukta segment renkleri `/segments/forecast?horizon=` sınıfından gelir;
      "Tahmin: HH:MM için · model sürümü · son güncelleme" etiketi; tahmin yoksa canlıya düş.
- [ ] 6.6 **Otomatik aylık yeniden eğitim:** Pi'de worker'ın bellek sınırı tam eğitime yetmez.
      Compose'a `profiles: [train]` ile `trainer` servisi ekle (aynı imaj, `mem_limit` Pi RAM'ine göre
      4–6 GB). Host'ta systemd timer (ayda bir, gece) `docker compose --profile train run --rm trainer`
      çalıştırır. Trainer: bin deposundan (artık her gece `export_daily_segment_bins` ile kendiliğinden
      büyüyor) son 120 günle eğitir; **champion'ı aynı test penceresinde değerlendiren** bir
      `evaluate-artifact` CLI komutu ekle; yeni model daha iyiyse `LATEST`'i günceller, değilse
      bırakır; sonucu Telegram'a gönderir. systemd unit/timer dosyalarını `deploy/systemd/` altına koy
      ve `docs/ops.md`'ye kurulumunu yaz.
- [ ] 6.7 Patch'teki worker kodu Postgres'e karşı henüz çalıştırılmadı: dev'de her job'u en az bir kez
      çalıştır ve sorunları düzelt (özellikle `_AGG_SQL`, `_LivePanelCache`, Redis pipeline boyutu).

**Kabul kriterleri:** dev/Pi'de her 15 dk Redis anahtarları yenileniyor; `generate_segment_forecasts`
Pi'de < 60 sn ve worker belleği (`docker stats`) < 1.2 GB; API uçları çalışıyor;
`segment_forecast_metrics` saatlik doluyor; frontend ufuk seçici çalışıyor; trainer bir kez elle
tetiklenip champion/challenger kararını vermiş.

---

## Faz 7 — Operasyon sertleştirme

- [ ] 7.1 **GHCR erişimi:** tercih edilen çözüm GHCR paketlerini public yapmak ve Pi'deki
      `docker login`'i kaldırmak (sır süresi derdi biter). Public olmayacaksa
      `SECRET_EXPIRY_GHCR_PAT` env'i ile Faz 1 alarmına bağla. Kararı rapora yaz.
- [ ] 7.2 `timescale/timescaledb:latest-pg16` → Pi'de çalışan sürüme sabitle
      (`SELECT extversion FROM pg_extension WHERE extname='timescaledb'`); yükseltme prosedürünü
      `docs/ops.md`'ye yaz. `redis:7-alpine` de minör sürüme sabitlensin.
- [ ] 7.3 Redis `maxmemory-policy allkeys-lru` → `volatile-lru` (ARQ kuyruk anahtarları
      atılmasın); tüm cache anahtarlarının TTL'li olduğunu kontrol et.
- [ ] 7.4 Production açılış kontrolü: `APP_ENV=production` iken `ADMIN_PASSWORD` veya
      `ADMIN_JWT_SECRET` varsayılan değerdeyse `critical` alarm + admin login'i reddet.
- [ ] 7.5 **Pi'ye erişim:** PPPoE IP değişince SSH deploy kırılır. Tailscale (GitHub Action'ı var)
      veya Cloudflare Tunnel ile deploy'u sabit adrese taşı; alternatif DDNS. Sitenin yayın yolu
      (reverse proxy / tunnel / SSL yenilemesi) repoda yok — `docs/ops.md`'ye mevcut kurulumu ve
      yenileme mekanizmasını yaz; UptimeRobot SSL süresi takibi (Faz 1.4) bunu izler.
- [ ] 7.6 **Deploy güvenliği:** imajları commit SHA ile de etiketle; deploy sonrası smoke test
      (`/api/v1/health` 200 + `data_age_seconds < 600`, 5 dk bekleyerek); başarısızsa önceki SHA
      etiketine geri dön ve Telegram'a bildir.
      **Geri dönüşte DB koddan ileride olabilir:** önceki imaja dönülünce DB, kodun bilmediği
      daha yeni bir migration'da kalır (örn. `alembic_version=0017`, eski imajda 0017 dosyası
      yok). Bugün `src.scripts.migrate` bu durumda "Can't locate revision" ile çöker; `api` ve
      `worker` `migrate`'in başarısını beklediği için geri dönüş tam kesintiye dönüşür.
      `migrate.py` DB'nin koddan ileride olduğunu tanımalı, uyarı loglayıp **şemayı geri
      almadan** exit 0 ile devam etmeli. Birim testiyle gelir.
- [ ] 7.7 `docs/ops.md` runbook: her alarm anahtarı ne demek, ne yapılır; sır yenileme tarihleri;
      B2'den geri yükleme; model geri alma; trainer'ı elle çalıştırma.

**Kabul kriterleri:** deploy PAT olmadan (ya da süresi izlenerek) çalışıyor; sürümler sabit;
açılış kontrolü testi; smoke test + geri dönüş bir kez denenmiş; runbook var.

---

## Faz 8 — 7 günlük müdahalesiz çalışma testi (bitiş kriteri)

- [ ] 8.1 7 gün boyunca hiçbir elle müdahale yok. Her gün günlük özet geliyor ve yeşil.
- [ ] 8.2 7 günün hepsi için `daily_manifests/*.json` → `status: complete`.
- [ ] 8.3 En az bir `restore_drill`, bir `retrain_location_models`, bir `refresh_segment_profile`
      başarılı.
- [ ] 8.4 Kasıtlı arıza tatbikatları (staging/dev veya kısa süreli prod): TKM erişimini 30 dk kes →
      alarm + düzelme; B2 remote'u 2 saat geçersiz yap → backlog alarmı, sonra kendiliğinden
      catch-up; worker'ı durdur → healthchecks.io dışarıdan alarm.
- [ ] 8.5 Segment ve lokasyon tahminlerinin 7 günlük canlı doğruluğu raporda (ufuk bazında MAE,
      sınıf doğruluğu, persistence'a göre iyileşme).

---

## Reviewer kontrol listesi (her fazda bakılacaklar)

- Kabul kriterlerinin kanıtı raporda mı, gerçekten sağlanıyor mu?
- Migration'lar idempotent mi, ORM ile tutarlı mı, `init.sql`'e dokunulmamış mı?
- Arşiv güvenlik prensipleri korunuyor mu? Hiçbir yol doğrulanmamış veriyi silebiliyor mu?
- Hata yolları: exception yutulup başarı gibi mi raporlanıyor? Alarm üretiyor mu?
- Zaman dilimi: DB UTC, takvim özellikleri İstanbul yereli mi?
- Eğitim/canlı (train/serve) tutarlılığı: aynı özellik kodu, aynı toplama mantığı mı?
- Pi bellek/süre sınırları; büyük sorgular parça parça mı?
- Sır yok, yeni env'ler `.env.example`'da, bağımlılıklar pinli.
- Mevcut API sözleşmeleri bozulmamış (frontend çalışıyor).
- Testler anlamlı mı (sadece "çalışıyor mu" değil, kenar durumlar)?
- `CLAUDE.md` / `docs/ops.md` güncel mi?

---

## Faz Raporları

<!-- Claude Code her fazın sonunda şablona göre buraya ekler. -->

### Faz 0 — Hazırlık ve hazır kodun eklenmesi
- **Branch / PR:** `faz-0-hazirlik` (`main` @ `9474bff`'ten) ·
  https://github.com/oguzhangkckc/python-traffic-prediction/pull/5
- **Yapılanlar:**
  - 0.1 `main`'den `faz-0-hazirlik` açıldı.
  - 0.2 Plan `docs/PLAN_OTONOM_CALISMA.md` olarak eklendi (kökteki kopya buraya taşındı).
  - 0.3 `git apply --index segment_forecast.patch` çakışmasız uygulandı (20 dosya, +3466). Commit
    `c74f7c3` patch'in birebir kendisi: `git patch-id --stable` iki tarafta da `3aeeadc3…`.
    `segment_forecast.patch` dosyası repoya eklenmedi.
  - 0.4 `pip install -r requirements.txt -c constraints.txt` → yerel venv prod pinlerine
    hizalandı (duckdb 2.0.1, holidays 0.111, pandas 3.0.5, numpy 2.4.6, lightgbm 4.7.0);
    `pip check`: "No broken requirements found". Yeni bağımlılıkların Pi için hazır wheel'i
    var (`duckdb-2.0.1-cp311-…manylinux_2_28_aarch64.whl` 21.2 MB, `holidays-0.111-py3-none-any`
    2.0 MB): CI'daki `linux/arm64` build'i kaynaktan derlemeye düşmez.
  - 0.5 Dev TimescaleDB (2.32.3) + `src.scripts.migrate` → 0015 uygulandı, iki kez ve tekrar
    senaryolarında hatasız (kanıt aşağıda).
  - 0.6 Sentetik uçtan uca deneme koştu, rapor aşağıda.
  - 0.7 Davranış değişikliği yok (kanıt aşağıda).
  - Ek (kullanıcı onaylı, bkz. sapmalar): `src/scripts/migrate.py`, `migrations/env.py`,
    `tests/unit/test_migrate.py` (commit `a6db72d`); `.env.example`.
  - `CLAUDE.md`: yeni modül, ORM modelleri, migration aralığı, CLI komutları, SEGFC_* ve
    migrate'in yeni self-heal sırası.
- **Plandan sapmalar ve nedenleri:**
  1. **`src/scripts/migrate.py` düzeltildi (kullanıcı onaylı).** Eksik tablo kontrolü
     `upgrade head`'den *önce* yapılıyordu. Yeni tablo ekleyen, henüz koşmamış 0015 de "eksik
     tablo" göründüğü için prod'daki ilk deploy'da `stamp base` + 0001→0015'in tamamı baştan
     koşacaktı. Bu tekrarda 0005, 0014'ün sildiği `idx_segment_traffic_join` index'ini prod'daki
     tüm `segment_traffic` üzerinde yeniden kuruyor, 0014 de hemen siliyor. `api`/`worker` bu
     bitene kadar başlamadığından toplama boşluğu ve Pi'de disk/IO yükü oluşacaktı. Aynı şey
     sonraki fazların her yeni tablosunda tekrar edecekti. Dev'de 0014'e indirilmiş DB ile
     önce sorun, sonra düzeltme doğrulandı. Artık önce `upgrade head`, sonra kontrol; hâlâ
     eksik varsa self-heal aynen çalışıyor.
  2. **`migrations/env.py`: `fileConfig(..., disable_existing_loggers=False)`.** Varsayılan `True`,
     alembic süreç içinden çağrılınca migrate'in logger'ını kapatıyordu. "Şema güncel." hiç
     basılmıyordu; upgrade sonrasına taşınan self-heal uyarısı da deploy loglarından kaybolacaktı.
  3. **`.env.example` oluşturuldu (kullanıcı onaylı).** Planın kuralı onu istiyor ama repoda
     yoktu. Sır içermiyor, yalnızca SEGFC_* bölümü var; mevcut `.env`'e dokunulmadı.
  4. Dev'de yalnızca `timescaledb` servisi başlatıldı (`up -d timescaledb`). 6379 portu
     makinede başka bir projenin Redis container'ında; migration ve sentetik deneme Redis
     kullanmıyor.
  5. Sentetik deneme `/tmp/synth*` yerine oturumun geçici scratchpad dizininde
     (`…/scratchpad/synth`, `synth_bins`, `synth_models`) koştu. Komutlar ve parametreler aynı.
  6. Ruff: patch kodu reviewer'ın test ettiği hâliyle bırakıldı (kullanıcı kararı); döküm aşağıda.
- **Yeni env değişkenleri** (hepsi `.env.example`'da açıklamalı; Faz 0'da hiçbir job/endpoint
  okumuyor, yalnızca `get_settings()` örnekliyor): `SEGFC_ENABLED=true`, `SEGFC_BIN_MINUTES=15`,
  `SEGFC_HORIZONS=15,30,60,120,180,360,720,1440`, `SEGFC_ARTIFACTS_DIR`, `SEGFC_BINS_DIR`,
  `SEGFC_GEOMETRY_PATH`, `SEGFC_LATEST_TTL_SECONDS=3600`, `SEGFC_RUN_TTL_SECONDS=93600`,
  `SEGFC_HISTORY_DAYS=7`, `SEGFC_PROFILE_WINDOW_DAYS=56`. Şablon dosyadan okununca
  `SegmentForecastSettings` varsayılanlarının birebir aynısını veriyor (10 alan).
- **Migration'lar:** `0015_add_segment_forecast_tables` (down_revision `0014`):
  `segment_traffic_15m` (hypertable, 1 gün chunk, 21 gün retention) + `segment_forecast_metrics`
  (+ `idx_segment_forecast_metrics_h`). Tümü `IF NOT EXISTS` / `if_not_exists => TRUE`.
  `docker/init.sql`'e dokunulmadı.
- **Test çıktısı:**
  ```
  $ pytest tests/unit -q
  tests/unit/test_archive_uploader.py ....                                 [ 23%]
  tests/unit/test_migrate.py ...                                           [ 41%]
  tests/unit/test_segment_forecast.py ..........                           [100%]
  ============================= 17 passed in 28.28s ==============================
  ```
  Mevcut 4 + patch 10 + yeni 3. `test_migrate.py` eski `migrate.py`'ye karşı koşturuldu:
  3/3 kırmızı (`assert [('stamp', 'b...ade', 'head')] == [('upgrade', 'head')]`), yani test
  gerçekten sırayı denetliyor.
  ```
  $ ruff check <değişen dosyalar>          # main → branch
  yeni dosyalar (patch, 16 .py dosyası)      0 → 214
    126 E501 line-too-long
     51 N806 / 11 N803 / 2 N802            (ML notasyonu: X, R, S, T, Xa …)
     14 UP017 / 6 UP037                    (otomatik düzeltilebilir)
      4 B905 zip-without-explicit-strict
      F (pyflakes: tanımsız isim, kullanılmayan import): 0
  src/infrastructure/database/models.py     40 → 52   (+12 UP045 Optional[...], dosyanın mevcut stili)
  config/settings.py                         1 → 1
  src/scripts/migrate.py                     1 → 1    (I001 import sırası, main'de de var)
  migrations/env.py                          1 → 1    (I001, main'de de var)
  tests/unit/test_migrate.py                 0
  src+config+migrations+tests toplamı      259 → 485
  ```
  CI'da ruff kapısı yok; pre-commit yalnızca frontend eslint koşuyor (her commit'te geçti).
- **Kabul kriterleri kanıtı:**
  1. *Testler yeşil:* yukarıda (17 passed).
  2. *Migration iki kez çalışıyor:* taze dev volume (init.sql) üzerinde son kodla:
     ```
     $ python -m src.scripts.migrate        # 1. koşu → exit 0
     INFO  [alembic.runtime.migration] Running upgrade  -> 0001
     …                                       (0001 → 0014)
     INFO  [alembic.runtime.migration] Running upgrade 0014 -> 0015
     INFO  [__main__] Şema güncel.
     $ python -m src.scripts.migrate        # 2. koşu → exit 0
     INFO  [__main__] Şema güncel.
     $ psql -c '\d segment_traffic_15m'
      bin_start timestamptz not null | segment_id integer not null | speed_kmh real |
      speed_mean real | congestion_class smallint | n_obs smallint
      Indexes: "pk_segment_traffic_15m" PRIMARY KEY, btree (bin_start, segment_id)
               "segment_traffic_15m_bin_start_idx" btree (bin_start DESC)
     timescaledb_information.hypertables  → segment_traffic_15m | num_dimensions 1
     timescaledb_information.dimensions   → bin_start | 1 day
     timescaledb_information.jobs         → policy_retention | {"drop_after": "21 days", …}
     alembic_version → 0015 ; to_regclass('segment_forecast_metrics') → segment_forecast_metrics
     ```
     0015'in gerçekten idempotent olduğunu gösteren ek koşular (hepsi exit 0):
     ```
     alembic stamp 0014 && alembic upgrade head   → "Running upgrade 0014 -> 0015" mevcut tablolar üzerinde
     alembic stamp base --purge && upgrade head   → 15 migration dolu (head) DB üzerinde baştan
     alembic downgrade -1 && upgrade head         → tablolar silinip yeniden oluştu; son: 0015|hypertable 1|retention 1
     ```
     migrate düzeltmesinin kanıtı (dev'de prod durumu simülasyonu, DB 0014'te):
     ```
     # ESKİ kod
     WARNING Şemada eksik tablo(lar) var: segment_forecast_metrics, segment_traffic_15m — alembic
             geçmişi 'base'e alınıp tüm migration'lar yeniden koşuluyor
     Running upgrade  -> 0001 … Running upgrade 0014 -> 0015           (15 migration)
     # YENİ kod
     INFO  [alembic.runtime.migration] Running upgrade 0014 -> 0015, Add segment_traffic_15m …
     INFO  [__main__] Şema güncel.
     # YENİ kod, takılmış revision (version=0015 ama segment_forecast_metrics silindi)
     WARNI [__main__] upgrade head sonrası şemada eksik tablo(lar) var: segment_forecast_metrics — …
     Running upgrade  -> 0001 … Running upgrade 0014 -> 0015
     INFO  [__main__] Şema güncel.          → sonra: version=0015 tablo=segment_forecast_metrics
     ```
  3. *Sentetik backtest raporu* (520 segment, 63 gün; ingest: 64 gün yazıldı, 3,035,574 bin
     satırı, 9 günde eksik saat = üreticinin simüle ettiği kesintiler + aralık kenarları).
     Süre / tepe bellek (geliştirme Mac'i, `/usr/bin/time -l`): synth 53.5 sn / 277 MB RSS,
     ingest 9.6 sn / 359 MB, train 74.0 sn / 1.33 GB.
     ```
     # Segment Trafik Tahmini — Backtest Raporu

     - Model sürümü: `v20261216_0817`
     - Veri aralığı: 2026-09-20 00:00:00+00:00 → 2026-11-23 00:00:00+00:00 (UTC)
     - Test dönemi: 2026-11-16 00:00:00+00:00 → 2026-11-23 00:00:00+00:00 (eğitimde görülmedi)
     - Segment sayısı: 520
     - Bin: 15 dk · Ufuklar: 15 dk, 1 sa, 6 sa

     ## Ufuk bazında doğruluk (test dönemi)

     | Ufuk | MAE model | MAE persistence | MAE profil | Skill | Sınıf doğruluğu | ±1 sınıf | Yoğun F1 | Zirve MAE |
     |---|---|---|---|---|---|---|---|---|
     | 15 dk | 2.44 | 2.98 | 2.91 | %16.1 | %98.6 | %100.0 | 0.933 | 2.26 |
     | 1 sa | 2.81 | 4.78 | 2.91 | %3.3 | %98.2 | %100.0 | 0.906 | 2.71 |
     | 6 sa | 2.86 | 7.90 | 2.91 | %1.8 | %98.1 | %100.0 | 0.885 | 2.79 |

     MAE: ortalama mutlak hata (km/h, 15 dk'lık medyan hız). Skill: en iyi baseline'a göre MAE iyileşmesi.
     Sınıf: TKM yoğunluk sınıfı (1 Açık · 2 Akıcı · 3 Yoğun · 4 Çok Yoğun). Yoğun F1: sınıf ≥ 3 tespiti.
     Hız→sınıf eşlemesinin üst sınırı (gerçek hız ile): %99.9 sınıf doğruluğu.
     ```
     15 dk'da model MAE'si 2.44 < persistence 2.98 ve < profil 2.91 ✔.
  4. *Davranış değişikliği yok / `job_manager` çıktısı değişmedi:*
     ```
     $ python -m src.services.job_manager   # main'de ve branch'te
     diff before after → fark yok
     sha256 (iki çıktı): 3b30864c27485305529494c4da87ad3e18a73568cbc14199293a977435c1e8ba
     ```
     Kayıtlı 9 job aynı (generate_predictions … backup_schema_metadata). `src/api`,
     `job_manager.py`, `worker.py`, `segment_worker.py`, compose dosyaları, `Dockerfile` ve
     `.github/` değişmedi. Yeni modülü kendi dosyaları dışında import eden yer yok; yalnızca
     ayar sınıfı, ORM modelleri ve migration ona atıf yapıyor. Deploy'a etkisi: `migrate`
     servisi 0015'i uygular (iki boş tablo + bir retention job'u) ve imaja duckdb + holidays
     girer. `migrate.py`'nin sırası değişti (onaylı, sapma 1).
- **Canlıya alırken yapılacak tek seferlik işler:** Faz 0 için elle iş yok. Merge sonrası
  isteğe bağlı kontrol (Pi'de): `docker compose -f docker-compose.prod.yml logs migrate` →
  yalnızca `Running upgrade 0014 -> 0015` ve `Şema güncel.` görünmeli; "eksik tablo" uyarısı
  ve 0001'den başlayan zincir **görünmemeli**.
- **Açık kalan riskler:**
  - `src/services/segment_forecast_worker.py` henüz Postgres/Redis'e karşı çalıştırılmadı
    (plan 6.7; Faz 3/6'da bağlanırken).
  - `SEGFC_ENABLED` varsayılanı `true`. Planın "varsayılan güvenli" kuralı açısından Faz 6'da
    job'lar bağlanırken gözden geçirilmeli (artefakt yoksa job zaten atlıyor).
  - Merge sonrası prod'da `segment_traffic_15m` için 21 günlük retention job'u oluşacak; tabloya
    Faz 3'e kadar yazan yok (boş, zararsız).
  - Eğitim belleği: 300K satırlık sentetik eğitimin tepe RSS'i 1.33 GB. Varsayılan
    `--max-train-rows 1_500_000` Pi worker sınırına (1536m) sığmaz; bu, plan 6.6'daki ayrı
    trainer servisi kararıyla uyumlu.
  - Ruff: patch yeni dosyalarda 214, models.py'de 12 bulgu ekliyor (kullanıcı kararıyla
    bırakıldı; repo zaten temiz değil, ileride ayrı bir temizlik işi olabilir).
  - `.env.example` şimdilik yalnızca SEGFC_* içeriyor; mevcut değişkenler (DB_*, TKM_*,
    ARCHIVE_* …) listelenmedi.
  - Yerel geliştirme venv'i prod pinlerine (pandas 3.x, numpy 2.4) yükseltildi. Bu
    pinlerle test edilmemiş eski notebook'lar yerelde etkilenebilir; prod etkilenmez, zaten
    bu pinlerle çalışıyor.

### Faz 1 — İzleme ve alarm
- **Branch / PR:** `faz-1-alarm` (`main` @ `adffc4b`'den) ·
  https://github.com/oguzhangkckc/python-traffic-prediction/pull/6
- **Yapılanlar:**
  - 1.1 Bildirim katmanı `src/infrastructure/notify/`:
    - `base.py`: `Notifier` arayüzü, `NoopNotifier`, `CompositeNotifier`, seviyeler
      (`info`/`warning`/`critical`), mesaj formatı (emoji + başlık + detay + İstanbul saatiyle
      ilk görülme).
    - `telegram.py`: httpx `sendMessage`, 10 sn timeout, 3 deneme (429/5xx/ağ hatası tekrar
      denenir, diğer 4xx denenmez). Token içeren URL logda maskelenir (`httpx` logger filtresi;
      hata logunda yalnızca exception türü).
    - `email.py`: SMTP (465 SSL, diğer portlarda STARTTLS) — opsiyonel.
    - `factory.py`: `build_notifier`; `NOTIFY_ENABLED=false` ya da kanal yoksa no-op +
      tek seferlik uyarı.
    - `alerts.py`: `AlertManager`. Redis `alert:state:{key}`; warning 6 sa / critical 1 sa
      tekrar bastırma; seviye yükselince hemen gönderim; düzelince "✅ Düzeldi: … (süre: X dk)"
      ve state silinir; gönderilemeyen alarm sonraki turda tekrar denenir.
  - 1.2 Heartbeat:
    - `src/services/job_heartbeat.py`: `with_heartbeat` (`functools.wraps`), `job:last_ok:{ad}`
      / `job:last_err:{ad}` (30 gün TTL), exception yeniden fırlatılır.
    - `job_manager.py`: `JobDefinition.max_silence`. Registry `_job()` yardımcısıyla kuruluyor;
      her fonksiyon cron oluşturulmadan önce sarılıyor, yani `fn` ve `cron_job` aynı sarılı
      fonksiyon. Açılışta `worker:started_at` yazılıyor ve kanal uyarısı loglanıyor.
    - Başarısızlığı `False` ile bildirecek şekilde düzenlenen job'lar:
      - `collect_segment_traffic`: çekme/DB hatası ve boş yanıt;
      - `sync_tunnel_segments`, `sync_segment_geometry`;
      - `generate_predictions`, `collect_weather`: hiçbir lokasyon başarılı değilse;
      - `archive_segment_traffic`: denenen saatlerin hepsi başarısızsa;
      - `cleanup_archived_data`: temizlenemeyen saat kalırsa;
      - `backup_schema_metadata`: herhangi bir adım başarısızsa.
  - 1.3 `src/services/monitor_worker.py` (`monitor_system`, her 5 dk :02/:07/…) ve
    `src/services/monitor_checks.py` (saf eşik fonksiyonları):
    - Kontroller: `data_stale`, `tkm_frozen`, `tkm_schema`, `job_stale:{ad}`, `archive_failed`,
      `archive_backlog`, `archive_retry`, `disk`, `predictions_stale`, `secret_expiry:{AD}`.
    - Her kontrol ayrı `try` içinde; kontrolün kendisi hata verirse `check_error:{ad}` uyarısı
      üretilir, diğerleri çalışmaya devam eder.
    - TKM kayıt/atlanan sayıları için `src/services/tkm_metrics.py` eklendi: `tkm:last_count`,
      `tkm:last_skipped`, 24 saatlik sayım zset'i, `Date` değişim zamanı.
    - Collector artık parse edilemeyen kayıtları sayıyor: `SegmentDataResponse.skipped`.
  - 1.4 `HEALTHCHECK_PING_URL`: her turda GET; açık critical varken `<url>/fail`.
    `docs/ops.md` yazıldı: healthchecks.io (5 dk / 15 dk), Telegram botu, UptimeRobot (health +
    SSL), `SECRET_EXPIRY_*`, alarm anahtarı sözlüğü.
  - 1.5 `daily_summary` (06:00 UTC): snapshot sayısı/kapsama, arşivlenen/eksik saat, disk + DB
    boyutu, açık alarmlar. Tahmin doğruluğu satırı Faz 5/6'da eklenecek.
  - 1.6 `/api/v1/health`: eski 4 alan aynen; eklenenler `data_age_seconds`,
    `archive_backlog_hours`, `open_alerts`, `jobs`, `monitor_checked_at`. Yalnız Redis okunur
    (`monitor:status` + `tkm:last_collected_at`); veri 600 sn'den eskiyse `degraded`.
  - 1.7 Testler: `tests/unit/` altında 6 yeni dosya (90 test) ve `tests/integration/
    test_monitor_integration.py` (2 test); `pyproject.toml`'a `integration` marker'ı eklendi.
  - Dev Redis için `docker/docker-compose.dev.redis6380.yml` (`ports: !override ["6380:6379"]`).
  - Plan güncellemeleri (reviewer notları): 7.6'ya "DB koddan ileride → migrate uyarı + exit 0"
    maddesi (uygulama Faz 7'de); 0.2'ye `.env.example` büyütme ve `ruff --select F,E9,B`
    kuralları; 1.2'ye `functools.wraps` gerekçesi; 1.7'ye 6380 notu.
  - `.env.example` Faz 1 bölümü, `CLAUDE.md` (yeni modüller, komutlar, env'ler, `.env` yorum
    tuzağı).
- **Plandan sapmalar ve nedenleri** (hepsi küçük; davranışı plandakinden geniş ya da güvenli tarafta):
  1. **Heartbeat referansı `max(last_ok, worker:started_at)`.** Planda `now - last_ok`.
     - Hiç başarısı olmayan job (yeni kurulum) için başlangıç noktası gerekiyordu.
     - Worker uzun süre kapalı kalıp açıldığında eski `last_ok` yüzünden 11 job aynı anda
       critical olmasın; o kesintiyi `data_stale` zaten raporluyor.
     - *Review E1 ile daraltıldı:* bu kural artık yalnız başarısızlık kaydı yokken geçerli;
       aşağıda "Review düzeltmeleri".
  2. **`tkm_frozen`, `data_stale` açıkken bastırılır.** Toplama durunca `Date` de değişmez; aynı
     arıza için iki alarm gitmesin.
  3. **Arşiv birikmesi yalnız `archive_state`'ten hesaplanıyor.** En eski arşivlenmemiş saat =
     min(bitmemiş en eski saat, son verified/cleaned + 1 sa).
     - Mevcut `oldest_unarchived_hour()` cutoff öncesindeki tüm `segment_traffic` üzerinde
       GROUP BY ve saat başına bir `archive_state` sorgusu yapıyor; 5 dakikada bir Pi'de koşmak
       için ağır.
     - `retry_count > 3` yalnız bitmemiş saatlerde sayılıyor: sayaç başarıdan sonra
       sıfırlanmıyor, yoksa bir kez zorlanıp arşivlenen saat sonsuza dek alarm üretirdi.
     - `ARCHIVE_ENABLED=false` iken arşiv kontrolleri atlanıyor.
  4. **Disk kontrolü tek yol ölçüyor:** `MONITOR_DISK_PATH`, varsayılan
     `/var/lib/traffic-archive`.
     - Worker container'ı DB volume'ünü görmüyor. Named volume'ler aynı host diskinde olduğundan
       bu yol DB'nin diskini de kapsıyor.
     - `pg_database_size` alarm detayında ve `monitor:status`'ta. Ayrı bir "DB volume"
       ölçümü yok.
  5. **`tkm_schema` düşüş kuralı en az 30 örnek ister.** Deploy sonrası ilk dakikalarda medyan
     anlamsız; atlanan oran kuralı (>%5) ilk turdan itibaren geçerli.
  6. **Boş TKM yanıtı (0 kayıt) artık başarısızlık:** `False` dönüyor ve `tkm:last_collected_at`
     tazelenmiyor. Önceden "0 kayıt kaydedildi" başarı gibi geçiyordu.
  7. **Ek env'ler:** `NOTIFY_TELEGRAM_API_URL` (yerel sahte sunucu/test),
     `NOTIFY_WARNING_REPEAT_HOURS` / `NOTIFY_CRITICAL_REPEAT_HOURS`, `MONITOR_ENABLED`,
     `MONITOR_DISK_PATH`. Hepsinin varsayılanı planın davranışı.
  8. **Health'te `data_age_seconds`** iki Redis kaydının tazesinden hesaplanır:
     `tkm:last_collected_at` (her başarılı toplamada yazılır) ve monitörün DB'den okuduğu son
     kayıt. Ek olarak `monitor_checked_at` alanı var. Monitör çalışmış ama son 24 saatte veri
     bulamamışsa da `degraded`.
  9. **`archive_worker.py` içindeki 2 eski ruff bulgusu düzeltildi:** kullanılmayan
     `AsyncSessionLocal` importu ve `proc` değişkeni. Dosya değiştiği için yeni kural
     (`ruff --select F,E9,B` temiz) gereği.
  10. **Entegrasyon testi dev DB'yi kalıcı değiştirmiyor.** Her şey tek transaction'da yapılıp
      geri alınıyor (son 24 saatlik veri transaction içinde gizleniyor); Redis'te db 15
      kullanılıyor.
- **Yeni env değişkenleri** (hepsi `.env.example`'da açıklamalı, sır içermiyor):
  - Bildirim: `NOTIFY_ENABLED=true`, `NOTIFY_TELEGRAM_BOT_TOKEN`, `NOTIFY_TELEGRAM_CHAT_ID`,
    `NOTIFY_TELEGRAM_API_URL=https://api.telegram.org`, `NOTIFY_SMTP_HOST`,
    `NOTIFY_SMTP_PORT=587`, `NOTIFY_SMTP_USER`, `NOTIFY_SMTP_PASSWORD`, `NOTIFY_SMTP_FROM`,
    `NOTIFY_SMTP_TO`, `NOTIFY_WARNING_REPEAT_HOURS=6`, `NOTIFY_CRITICAL_REPEAT_HOURS=1`.
  - İzleme: `MONITOR_ENABLED=true`, `MONITOR_DISK_PATH=/var/lib/traffic-archive`,
    `HEALTHCHECK_PING_URL`, `SECRET_EXPIRY_<AD>=YYYY-MM-DD` (örnekler yorum satırında).
  - Hiçbiri tanımlı değilken sistem hatasız çalışıyor (kanıt aşağıda).
- **Migration'lar:** yok. Durum Redis'te tutuluyor.
- **Test çıktısı:**
  ```
  $ pytest tests/unit -q
  tests/unit/test_archive_uploader.py ....                                 [  3%]
  tests/unit/test_health.py ......                                         [  9%]
  tests/unit/test_job_heartbeat.py .............                           [ 21%]
  tests/unit/test_migrate.py ...                                           [ 24%]
  tests/unit/test_monitor_checks.py ..........................             [ 48%]
  tests/unit/test_monitor_worker.py ..............                         [ 61%]
  tests/unit/test_notify.py .........................                      [ 85%]
  tests/unit/test_segment_forecast.py ..........                           [ 94%]
  tests/unit/test_segment_worker_signals.py ......                         [100%]
  ======================== 107 passed, 1 warning in 6.37s ========================
  ```
  Mevcut 17 + yeni 90. Tek uyarı, fastapi'nin TestClient'ının kütüphane içi deprecation uyarısı
  (`StarletteDeprecationWarning: Using httpx with starlette.testclient …`).
  ```
  $ REDIS_PORT=6380 pytest tests/integration -m integration -q      # dev DB 5433 + Redis 6380
  tests/integration/test_monitor_integration.py ..                         [100%]
  ============================== 2 passed in 0.69s ===============================
  ```
  ```
  $ ruff check --select F,E9,B <yeni/değişen 25 .py dosyası>
  All checks passed!
  ```
  Dosyalar: `config/settings.py`, `src/api/v1/routes/health.py`,
  `src/data/collectors/segment_collector.py`, `src/infrastructure/notify/*.py` (6),
  `src/services/{archive_worker,job_heartbeat,job_manager,monitor_checks,monitor_worker,
  segment_worker,tkm_metrics,worker}.py`, `tests/integration/test_monitor_integration.py`,
  `tests/unit/{conftest,test_health,test_job_heartbeat,test_monitor_checks,test_monitor_worker,
  test_notify,test_segment_worker_signals}.py`.
- **Kabul kriterleri kanıtı:**
  1. *Entegrasyon senaryosu (log/mesaj kanıtı).*
     - Ortam: dev DB (5433) + dev Redis 6380'de, gerçek worker (`arq …UnifiedWorkerSettings`),
       `ARCHIVE_ENABLED=false` (B2'ye dokunulmadı).
     - Telegram ve healthchecks.io yerine localhost'ta sahte HTTP sunucusu
       (`NOTIFY_TELEGRAM_API_URL=http://127.0.0.1:8765`, `HEALTHCHECK_PING_URL=…/hc/faz1-test`);
       token sahte.
     - Akış: 12:19 sağlıklı başlatma → 12:22:37 worker `TKM_BASE_URL=http://127.0.0.1:9` ile
       yeniden başlatıldı (son kayıt 12:22:02) → 12:47:37 doğru URL'yle yeniden başlatıldı.

     Sahte sunucunun aldığı her istek (İstanbul saati):
     ```
     12:22:00 telegram 🚨 CRITICAL: Disk doluyor | /: %93.9 dolu; veritabanı 0.03 GB. | İlk görülme: 16.12.2026 12:22 (İstanbul)
     12:22:00 telegram ⚠️ WARNING: Lokasyon tahminleri üretilmiyor | predictions tablosunda hiç kayıt yok. | İlk görülme: …12:22
     12:22:00 telegram ⚠️ WARNING: Sır süresi doluyor: TEST_PAT | 2026-12-26 — 10 gün kaldı. | İlk görülme: …12:22
     12:22:00 healthcheck /hc/faz1-test/fail
     12:27:00 telegram ✅ Düzeldi: Disk doluyor (süre: 5 dk)
     12:27:00 healthcheck /hc/faz1-test
     12:32:00 healthcheck /hc/faz1-test                       ← veri 9 dk 58 sn: henüz eşik altında
     12:37:00 telegram 🚨 CRITICAL: Canlı veri toplanmıyor | Son kayıt 14 dk önce (16.12.2026 12:22). | İlk görülme: 16.12.2026 12:37 (İstanbul)
     12:37:00 telegram ⚠️ WARNING: Job sessiz: collect_segment_traffic | 14 dk'dır başarılı çalışmadı (izin verilen 10 dk); worker 16.12.2026 12:22 açıldığından beri başarı yok; son hata 16.12.2026 12:36. | …
     12:37:00 healthcheck /hc/faz1-test/fail
     12:42:00 healthcheck /hc/faz1-test/fail                  ← data_stale tekrar gönderilmedi
     12:47:00 telegram 🚨 CRITICAL: Job sessiz: collect_segment_traffic | 24 dk'dır … | İlk görülme: 16.12.2026 12:37 (İstanbul)   ← seviye yükseldi
     12:47:00 healthcheck /hc/faz1-test/fail                  ← data_stale yine gönderilmedi
     12:52:00 telegram ✅ Düzeldi: Canlı veri toplanmıyor (süre: 15 dk)
     12:52:00 telegram ✅ Düzeldi: Job sessiz: collect_segment_traffic (süre: 15 dk)
     12:52:00 healthcheck /hc/faz1-test
     ```
     - Toplayıcı bozulduktan 14,5 dk sonra alarm geldi (≤ 15 dk), düzeltildikten 4 dk sonra
       düzelme mesajı.
     - 12:22'deki disk alarmı gerçek: bu Mac'te `/` paylaşımlı APFS konteynerinde ve 460 GB'ın
       yalnız 28 GB'ı boş (`df`'nin %32'si yalnız sistem volume'ü). Sonraki koşularda
       `MONITOR_DISK_PATH=/Volumes/KINGSTON` (%67) verildi; düzelme mesajı da böylece görüldü.
     - `predictions_stale`: dev DB'de hiç tahmin yok (beklenen).

     Worker logundan:
     ```
     2026-12-16 12:27:04,395 INFO   4.03s ← cron:collect_segment_traffic ● False
     2026-12-16 12:37:00,442 CRITICAL ALARM [critical] data_stale: Canlı veri toplanmıyor — Son kayıt 14 dk önce (16.12.2026 12:22).
     2026-12-16 12:52:00,408 INFO ALARM düzeldi data_stale: Canlı veri toplanmıyor (15 dk)
     $ redis-cli GET job:last_err:collect_segment_traffic
     {"at": "2026-12-16T09:27:04.394435+00:00", "duration_s": 4.03, "error": "job başarısızlık bildirdi (False)"}
     ```
     Aynı senaryo otomatik testte: `tests/integration/test_monitor_integration.py`
     (gerçek şema + Redis; alarm → 5 dk sonra tekrar yok → düzelme "süre: 10 dk").
  2. *Aynı alarm 1 saat içinde tekrar gönderilmiyor.* Canlıda `alert:state:data_stale`:
     ```
     12:37  {"first_seen": "…09:37:00", "last_sent": "…09:37:00", "last_seen": "…09:37:00", "level": "critical", …}
     12:42  {"first_seen": "…09:37:00", "last_sent": "…09:37:00", "last_seen": "…09:42:00", …}
     12:47  {"first_seen": "…09:37:00", "last_sent": "…09:37:00", "last_seen": "…09:47:00", …}
     ```
     `last_seen` ilerliyor, `last_sent` sabit; sahte Telegram'a ikinci mesaj gitmedi. Saatin
     tamamı sahte saatle birim testinde: `test_critical_repeats_at_most_hourly` (11 tur × 5 dk
     sessiz, 60. dakikada tekrar), `test_warning_repeats_at_most_every_six_hours`,
     `test_escalation_sends_immediately_and_keeps_first_seen`.
  3. *Env yokken sistem hatasız çalışıyor.* Ortamda ve `.env`'de hiç `NOTIFY_*`/`HEALTHCHECK_*`
     yokken:
     ```
     $ REDIS_PORT=6380 REDIS_DB=1 python -c "…asyncio.run(monitor_system({}))"
     WARNING src.infrastructure.notify.factory: Bildirim kanalı tanımlı değil (NOTIFY_TELEGRAM_* / NOTIFY_SMTP_*) — alarmlar yalnızca loglanacak
     CRITICAL src.infrastructure.notify.alerts: ALARM [critical] data_stale: Canlı veri toplanmıyor — Son kayıt 15 dk önce (16.12.2026 12:22).
     WARNING src.infrastructure.notify.alerts: ALARM [warning] predictions_stale: Lokasyon tahminleri üretilmiyor — predictions tablosunda hiç kayıt yok.
     INFO src.services.monitor_worker: monitor_system: 22 kontrol, 2 açık alarm
     monitor_system dönüşü: True
     ```
     `/var/lib/traffic-archive` yerelde olmadığı için disk kontrolü atlandı (22 kontrol). Birim
     testleri: `test_no_channel_is_noop_and_warns_once`, `test_disabled_overrides_channels`,
     `test_runs_without_any_notify_env`.
  4. *Health yeni alanları dönüyor, eski istemciler bozulmuyor.* Gerçek API (`uvicorn`, dev DB +
     Redis 6380), toplayıcı bozukken 12:32:27:
     ```
     $ curl -s localhost:8001/api/v1/health
     {"status": "degraded", "database": true, "cache": true, "version": "0.1.0",
      "data_age_seconds": 626.7, "archive_backlog_hours": null, "open_alerts": 2,
      "jobs": {"generate_predictions": null, "collect_weather": "2026-12-16T09:30:03…",
               "collect_segment_traffic": "2026-12-16T09:22:02…", …, "daily_summary": null},
      "monitor_checked_at": "2026-12-16T09:32:00.264100+00:00"}
     ```
     Eski 4 alan aynı ad ve tipte. Frontend yalnız `health.status === 'healthy'` okuyor
     (`frontend/src/App.jsx:159`); veri durduğunda artık `degraded` görecek, planın istediği bu.
     `archive_backlog_hours` arşiv kapalı olduğu için `null`. Birim: `tests/unit/test_health.py`
     (monitor verisi yokken eski sözleşme, yeni alanlar, 600 sn eşiği, Redis yok, bozuk JSON).
  5. *Reviewer notu 4: job adları değişmedi.* `python -m src.services.job_manager` çıktısının
     Faz 1 öncesindeki 11 satırı, değişiklikten önce alınan çıktıyla `diff` ile birebir aynı
     ("ilk 11 satır aynı"). Sona iki yeni satır eklendi:
     ```
     JOB ADI                 AÇIKLAMA                                                 ZAMANLAMA
     generate_predictions    Aktif lokasyonlar için çok adımlı trafik hız tahmini ü…  Her saat başı (:00)
     collect_weather         Open-Meteo'dan 24 saatlik hava durumu tahminini güncel…  Günde 4 kez (00:30, 06:30, 12:30, 18:30)
     collect_segment_traffic  TKM API'den tüm İstanbul yol segmentlerinin anlık hız/…  Her 1 dakikada bir
     sync_tunnel_segments    TKM API'den tünel segment ID listesini çeker; yeni ID'…  Günlük 03:00 + worker başlangıcında
     sync_segment_geometry   TKM API'den tüm segment geometrilerini (koordinat) çek…  Haftalık Pazartesi 04:00
     archive_segment_traffic  Saatlik segment_traffic verisini Parquet olarak B2'ye …  Her saat :10
     cleanup_archived_data   B2'ye arşivlenmiş (verified) ve retention süresi dolmu…  Her saat :30
     write_daily_manifest    Dünün 24 saatlik arşiv özet manifestini oluşturur ve B…  Her gece 00:20
     backup_schema_metadata  Haftalık DB şeması ve küçük tabloların Parquet snapsho…  Haftalık Pazar 03:00
     monitor_system          Veri tazeliği, TKM, job heartbeat, arşiv, disk, sır ko…  Her 5 dakikada bir (:02, :07, …)
     daily_summary           Son 24 saatin özetini (snapshot, arşiv, disk, açık ala…  Her gün 06:00 UTC (09:00 İstanbul)
     ```
     ARQ'nun gördüğü adlar da aynı (önce/sonra):
     ```
     önce : ['cron:generate_predictions', …, 'cron:backup_schema_metadata']                       (9)
     sonra: ['cron:generate_predictions', …, 'cron:backup_schema_metadata', 'cron:monitor_system', 'cron:daily_summary']
     worker logu: Starting worker for 22 functions: generate_predictions, collect_weather, …, daily_summary, cron:generate_predictions, …, cron:daily_summary
     ```
     `test_registry_names_unchanged_and_wrapped` bunu kalıcı olarak denetliyor
     (`__qualname__`, `cron:<ad>`, `__wrapped__`).
  6. *Reviewer notu 5: dev Redis 6380.* `docker compose -f docker-compose.dev.yml -f
     docker-compose.dev.redis6380.yml up -d timescaledb redis` ve tüm komutlar `REDIS_PORT=6380`
     ile koştu; 6379'daki `morfy-redis` container'ı durdurulmadı, değiştirilmedi. İş bitince
     açtığım `traffic_timescaledb` ve `traffic_redis` durduruldu.
- **Canlıya alırken yapılacak tek seferlik işler** (adımlar `docs/ops.md`'de):
  1. **Telegram:** @BotFather ile bot aç, chat id'yi al; Pi'deki `.env`'e
     `NOTIFY_TELEGRAM_BOT_TOKEN` ve `NOTIFY_TELEGRAM_CHAT_ID` ekle. Worker'ı yeniden başlat ve
     ops.md'deki tek satırlık test komutuyla `True` + mesaj gör.
  2. **healthchecks.io:** check aç (Period 5 dk, Grace 15 dk, Telegram entegrasyonu); ping
     URL'sini `.env`'e `HEALTHCHECK_PING_URL` olarak ekle.
  3. **UptimeRobot:** `https://traffic.oguzhangokcekoca.com/api/v1/health` için HTTP(s) (ya da
     `"status":"healthy"` keyword) monitörü + SSL bitiş uyarısı.
  4. **Sır tarihleri:** Pi'deki `.env`'e gerçek tarihlerle `SECRET_EXPIRY_GHCR_PAT=…`,
     `SECRET_EXPIRY_B2_KEY=…` (ve süreli diğer sırlar).
  5. **Pi'deki `.env`'i kontrol et:** değerin yanında aynı satırda yorum olan satır
     (`KEY=   # açıklama`) kalmasın. python-dotenv yorumu değer olarak okur (aşağıda risk 1).
  6. Deploy sonrası 5 dk içinde `curl -s …/api/v1/health` çıktısında `monitor_checked_at` dolu
     olmalı; en geç ertesi 09:00'da günlük özet gelmeli.
- **Açık kalan riskler:**
  1. **Yerel `.env` tuzağı (bulundu, dokunulmadı):** yerel `.env`'de `REDIS_PASSWORD` satırında
     değer yerine yalnız yorum var.
     - python-dotenv yorum metnini parola olarak okuyor (16 karakter).
     - `redis_manager`'ın kurduğu URL'de `#` fragment başlattığı için istemci sessizce
       `localhost:6379`'a, yani başka projenin Redis'ine bağlanıyor. ARQ ise 6380'de AUTH
       hatasıyla açılmıyor.
     - Canlı koşu `REDIS_PASSWORD=` (boş) env'iyle yapıldı.
     - İlk bağlantı denemem (yalnız `PING` + `DBSIZE`, okuma) bu yüzden 6379'a gitti; oraya
       hiçbir şey yazılmadı.
     - Yerel `.env`'deki satırın düzeltilmesi sende. Pi'deki `.env`'de aynı kalıp varsa prod da
       etkilenir (tek seferlik iş 5).
  2. Dış ölü adam anahtarı healthchecks.io kurulmadan devrede değil. Worker ölürse içeriden
     alarm gidemez.
  3. Kontrolü artık çalışmayan alarmlar kendiliğinden düzelmez, `alert:state` TTL'iyle (7 gün)
     kaybolur. Örnek: `ARCHIVE_ENABLED=false` yapılınca açık arşiv alarmı ya da silinen bir
     `SECRET_EXPIRY_*`. O süre boyunca `open_alerts`'te görünür.
  4. Düzelme anında Telegram'a ulaşılamazsa düzelme mesajı kaybolur (state yine silinir; logda
     var).
  5. ARQ cron'ları sistem saat dilimine göre çalışır. Prod container'ında TZ ayarı yok (UTC),
     `daily_summary` 06:00 UTC = 09:00 İstanbul. Container'a ileride `TZ` verilirse tüm
     cron'lar kayar. Yerel Mac'te cron'lar İstanbul saatiyle çalışıyor; mevcut job'larda da
     böyle, değiştirilmedi.
  6. ARQ `job_timeout` (900 sn) ile iptal edilen job `CancelledError` alır; heartbeat bunu
     `last_err`'e yazmaz. `last_ok` da yazılmadığı için `job_stale` yine tetiklenir, yalnız
     "son hata" bilgisi eksik kalır.
  7. Disk kontrolü yalnız `MONITOR_DISK_PATH`'in diskini ölçer. DB volume'ü ileride başka bir
     diske taşınırsa ayrıca izlenmeli.
  8. Frontend'deki sağlık göstergesi veri 10 dk'dan eskiyse artık "degraded" gösterecek
     (bilinçli).

#### Review düzeltmeleri
Reviewer'ın iki engelleyici ve iki engelleyici olmayan bulgusu aynı branch'te düzeltildi.

- **E1 — Seyrek job'ların başarısızlığı worker yeniden başlatmalarıyla maskeleniyordu.**
  - `src/services/job_heartbeat.py`:
    - Başarısızlıkta `job:failing_since:{ad}` SET NX ile yazılıyor (ilk başarısızlık zamanı,
      aynı 30 gün TTL), başarıda siliniyor.
    - Başarısızlık sürdükçe TTL tazeleniyor (`EXPIRE`); zaman değişmiyor. Böylece 30 günden uzun
      süren başarısızlıkta referans sıfırlanmıyor.
    - `read_heartbeats` artık `JobHeartbeat(last_ok, last_err, failing_since)` döndürüyor.
  - `monitor_checks.check_job_heartbeat`:
    - `failing_since` varsa sessizlik `worker_started`'a bakılmadan ölçülüyor: referans
      `last_ok`, o yoksa `failing_since`.
    - `failing_since` yoksa eski kural (`max(last_ok, worker_started)`) aynen geçerli; uzun
      kesinti sonrası açılışta toplu alarm üretmeme korunuyor.
  - Testler:
    - `test_failing_weekly_job_not_masked_by_frequent_restarts`: reviewer senaryosu (son
      başarı 1 Aralık, 8 Aralık'ta başarısız, son açılış kontrolden 1 saat önce). 9., 12. ve
      15. günde warning, 17. ve 20. günde critical.
    - `test_failing_job_without_any_success_alarms_despite_restarts`: hiç başarısı yok,
      açılış 3 dk önce. Başarısızlığın 9. dakikasında alarm yok, 12. dakikada warning,
      21. dakikada critical.
    - `test_heartbeat_grace_after_worker_restart`: başarısızlık kaydı olmadan uzun kesinti
      sonrası açılışta alarm yok.
    - `test_failing_since_keeps_first_failure_and_clears_on_success` ve
      `test_wrapper_sets_and_clears_failing_since`: NX ilk zamanı koruyor; başarı anahtarı
      siliyor.
    - `test_failing_weekly_job_alerts_across_worker_restarts`: Redis → `run_monitor` uçtan
      uca; deploy 1 saat önce, son başarı 9 gün önce, başarısızlık 2 gün önce → warning.
- **E2 — İletilemeyen alarmlar sessiz kalıyordu.**
  - `src/services/monitor_worker.py`: `failing` artık iki durumda doğru.
    - Açık bir critical alarm var.
    - Açık bir alarmın `last_sent`'i None ve `first_seen`'i 30 dk'dan eski
      (`undelivered_alerts`).
  - Bu durumda ping `POST <url>/fail` olarak gidiyor. Gövde (`healthcheck_failure_reason`)
    UTF-8 güvenli kesilerek en fazla 1 KB: `Açık critical alarm: <başlıklar>` ve/veya
    `N alarm iletilemedi: <anahtarlar>`.
  - İletilemeyen alarmlar ayrıca ERROR olarak loglanıyor. Normal ping GET olarak kaldı.
    `NoopNotifier` True döndüğü için kanal yokken bu durum oluşmuyor.
  - Testler:
    - `test_undelivered_alert_fails_ping_after_30_min_then_recovers`: kanal sürekli False.
      0. dakikada normal ping. 35. dakikada gövde `1 alarm iletilemedi: predictions_stale`
      ve alarm her turda yeniden denendi. 40. dakikada kanal düzelince alarm iletildi ve
      ping normale döndü.
    - `test_noop_channel_is_not_undelivered`.
    - `test_failure_reason_is_clipped_to_1kb`.
    - `test_healthcheck_ping_ok_and_fail`: critical başlığı gövdede.
    - `test_ping_healthcheck_url_and_errors`: GET/POST yöntemleri, `/fail` URL'si, gövde
      baytları.
- **3 — E-posta kimlik bilgisi açık metin gitmesin.** `src/infrastructure/notify/email.py`:
  kullanıcı tanımlıyken bağlantı şifreli değilse (465 değil ve sunucu STARTTLS sunmuyorsa)
  `login` yapılmıyor, mesaj gönderilmiyor, ERROR loglanıp False dönülüyor.
  - Kimlik bilgisi yoksa düz relay'e gönderim aynen çalışıyor.
  - Testler: `test_email_refuses_login_without_tls` (login/gönderim yok, şifre logda yok),
    `test_email_without_credentials_may_send_plain`, `test_email_ssl_port_logs_in_without_starttls`.
- **4 — `tkm:counts`'a yalnız kaydedilen turlar giriyor.** `src/services/tkm_metrics.py`: zset'e
  ekleme, budama ve TTL `saved=True` koşulunda. `tkm:last_count` / `tkm:last_skipped` her turda
  yazılmaya devam ediyor; böylece boş yanıt `tkm_schema` kuralına yine görünür. Test:
  `test_unsaved_collection_does_not_refresh_last_collected` artık boş turun sayım serisine
  girmediğini de denetliyor.
- **Belgeler:** `docs/ops.md`:
  - healthchecks.io davranışı (POST `/fail` + sebep; iletilemeyen alarm; e-posta bildirimini de
    açık tutma önerisi);
  - `job_stale` satırı (`failing_since` kuralı);
  - e-posta TLS şartı.

  `.env.example`: `HEALTHCHECK_PING_URL` ve `NOTIFY_SMTP_*` açıklamaları.
- **Test çıktısı:**
  ```
  $ pytest tests/unit -q
  tests/unit/test_archive_uploader.py ....                                 [  3%]
  tests/unit/test_health.py ......                                         [  8%]
  tests/unit/test_job_heartbeat.py ...............                         [ 20%]
  tests/unit/test_migrate.py ...                                           [ 22%]
  tests/unit/test_monitor_checks.py ................................       [ 49%]
  tests/unit/test_monitor_worker.py ..................                     [ 63%]
  tests/unit/test_notify.py ............................                   [ 86%]
  tests/unit/test_segment_forecast.py ..........                           [ 95%]
  tests/unit/test_segment_worker_signals.py ......                         [100%]
  ======================== 122 passed, 1 warning in 6.32s ========================
  ```
  107 → 122 (+15 review testi). Uyarı öncekiyle aynı (TestClient deprecation).
  ```
  $ REDIS_PORT=6380 REDIS_PASSWORD= pytest tests/integration -m integration -q   # dev DB 5433 + Redis 6380
  tests/integration/test_monitor_integration.py ..                         [100%]
  ============================== 2 passed in 0.87s ===============================
  $ ruff check --select F,E9,B <Faz 1'de yeni/değişen 25 .py dosyası>
  All checks passed!
  ```
- **Job adları korunuyor:** `python -m src.services.job_manager` çıktısının ilk 11 satırı Faz 1
  öncesindeki çıktıyla `diff` ile birebir aynı ("ilk 11 satır Faz 1 öncesiyle aynı"). Tüm çıktı
  ilk PR'daki Faz 1 çıktısıyla da birebir aynı ("Faz 1 PR çıktısıyla birebir aynı").
  ARQ'nun gördüğü adlar:
  ```
  ['cron:generate_predictions', 'cron:collect_weather', 'cron:collect_segment_traffic',
   'cron:sync_tunnel_segments', 'cron:sync_segment_geometry', 'cron:archive_segment_traffic',
   'cron:cleanup_archived_data', 'cron:write_daily_manifest', 'cron:backup_schema_metadata',
   'cron:monitor_system', 'cron:daily_summary']
  ```
- **Canlı koşu:** E2 için canlı worker koşusu tekrarlanmadı. Davranış sahte saatle birim
  testlerinde (30 dk eşiği, POST gövdesi, kanal düzelince dönüş) ve `_ping_healthcheck`'in HTTP
  isteği `httpx.MockTransport` ile doğrulandı. Entegrasyon testleri dev DB + Redis 6380'de koştu;
  container'lar sonra durduruldu.
- **Canlıya alırken ek:** healthchecks.io check'inde Telegram entegrasyonunun yanında **e-posta
  bildirimini de açık tut**. Telegram'ın kendisi bozulduğunda (E2) haber oradan gelir.

### Faz 2 — Otomatik takvim (tatil, arife, Ramazan, elle istisnalar)
- **Branch / PR:** `faz-2-takvim` (`main` @ `7d882e8`'den) ·
  https://github.com/oguzhangkckc/python-traffic-prediction/pull/7
- **Yapılanlar:**
  - 2.1 `src/data/preprocessors/holiday_calendar.py` baştan yazıldı. Artık tek takvim kaynağı;
    CSV okumuyor.
    - Yıl başına `holidays.Turkey(years=y-1..y+1, language="tr")`, `lru_cache` ile ilk ihtiyaçta.
      Komşu yıllar şu yüzden dahil: 1 Ocak'a düşen bayramın arifesi ve yıl sınırını aşan bayram
      doğru çıksın.
    - Arife = her Ramazan/Kurban bloğunun ilk gününden önceki gün. Blok bazlı, çünkü aynı bayram
      bir yılda iki kez olabiliyor (2039'da Kurban hem Ocak'ta hem Aralık'ta).
    - `is_half_day` = arife ∪ 28 Ekim; tam gün tatile denk gelen yarım gün sayılmaz. Paketin
      kendi `half_day` kategorisiyle 2024–2040 arası birebir aynı (testte).
    - `is_ramadan` = Ramazan Bayramı'nın ilk gününden önceki 30 gün.
    - `is_official_holiday`, `day_info() -> DayInfo`, `religious_holidays(year)`,
      `package_available()`, `package_day_name()`.
    - **`is_holiday` = resmi tatil ∪ Ramazan/Kurban arifesi** (28 Ekim hariç; bkz. sapma 1).
    - tz'li `datetime` önce `Europe/Istanbul`'a çevriliyor; naive zaman yerel kabul ediliyor.
    - Paket import edilemezse gömülü 2025–2027 listesi kullanılıyor (`calendar_source(y)` =
      `package` / `fallback` / `none`). `none` olan yıllarda istisna fırlatılmıyor, tatilsiz
      hesaplanıyor.
    - **İstisna cache'i (reviewer notu 1):** saf fonksiyonlar DB'ye gitmiyor; yalnız process içi
      `_overrides` sözlüğünü okuyor.
      - Cache'i async `refresh_calendar_overrides()` dolduruyor (repository üzerinden).
      - Hata olursa önceki cache korunuyor ve hata çağırana fırlatılıyor.
      - Cache hiç dolmadıysa takvim istisnasız çalışıyor.
      - Cache'i dolduran yerler:
        - API: açılışta (15 sn timeout, hata → uyarı logu), sonra `lifespan`'daki saatlik
          arka plan görevi, ayrıca admin POST/DELETE'ten hemen sonra.
        - Worker: `_unified_startup`'ta (`calendar_startup`) ve yeni `refresh_calendar_overrides`
          job'unda (her saat :05, `max_silence` 3 sa).
  - 2.2 `src/segment_forecast/calendar.py` kendi listesini bıraktı, `holiday_calendar`'a delege
    ediyor.
    - Dış API aynı: `calendar_arrays`, `holiday_dates`, `half_day_dates`, `covered_years`,
      sabitler.
    - Segment anlamı korundu: `holiday` = resmi tatil (istisnalar dahil), `half_day` = arife +
      28 Ekim, tatiller hariç.
    - `calendar_arrays` her benzersiz yerel gün için takvime soruyor; artık her yılda çalışıyor.
    - `holiday_dates()` cache'i istisna sürümüne göre geçersizleşiyor. `SEGFC_EXTRA_HOLIDAYS`
      korundu.
    - Mevcut 10 segment testi değiştirilmeden geçiyor.
  - 2.3 İstisnalar:
    - Migration `0016_add_calendar_overrides`: `CREATE TABLE IF NOT EXISTS`, PK `date`,
      `CHECK kind IN ('holiday','half_day','workday')`.
    - ORM `CalendarOverrideDB`; `src/data/repositories/calendar_override_repository.py`
      (`list_all`, `upsert` = `ON CONFLICT DO UPDATE`, `delete`).
    - Admin API (`src/api/v1/routes/admin.py`, mevcut JWT):
      - `GET /api/v1/admin/calendar-overrides`;
      - `POST` (upsert; `note` ≤500 karakter, boşsa NULL);
      - `DELETE /api/v1/admin/calendar-overrides/{YYYY-MM-DD}` (yoksa 404).
      - Yanıtta `package_name` alanı var: paketin o gün için ne dediği.
      - Route'lar `/{table_name}` catch-all'ından önce tanımlı.
    - Admin paneli: `frontend/src/components/CalendarOverrides.jsx`, sol menüde
      **Ayarlar → Takvim istisnaları**. Tarih, tür ve not formu, liste, sil (onaylı).
      `api.js`'e 3 fonksiyon eklendi.
  - 2.4 `check_calendar_package` (saf, `monitor_checks.py`) + `run_checks`'te
    `guarded("calendar", …)` adımı.
    - Gelecek yıl için (İstanbul yılı + 1) Ramazan ya da Kurban dönmüyorsa, ya da paket
      yüklenemiyorsa `warning` `calendar_package` "holidays paketi güncellenmeli".
    - Kontrol çökerse `check_error:calendar`.
  - 2.5 Eğitim ve script'ler:
    - `preprocess_locations.build_holiday_dates` artık `is_holiday` kullanıyor. 2015–2040 için eski
      algoritmayla (`holidays.Turkey` + dini bayram günü − 1) aynı küme veriyor (testte), yani
      eğitim verisinin TATİL kolonu değişmez.
    - `fill_gap.py`, `feature_engineer.py` ve `prediction_service.py` zaten `is_holiday`
      çağırıyordu; değişiklik gerekmedi.
    - `train_model.py` tatil kullanmıyor.
    - CSV yalnız notebook'lar ve eski-anlam testi için kaldı (imaja girmiyor).
  - 2.6 Testler:
    - `tests/unit/test_holiday_calendar.py` (17 test fonksiyonu, parametrelerle 28 durum):
      - 2026 bilinen tarihler, 2026 arifeleri;
      - 2028/2035 bayram listeleri, 2039 çift Kurban;
      - Ramazan penceresi; tz (`2026-10-28T22:30Z` → 29 Ekim);
      - istisna önceliği, geçersiz tür;
      - refresh başarılı ve başarısız; paket yokken fallback;
      - **2025 CSV'sinin 365 günü** (reviewer notu 3); eski eğitim algoritması; paketin
        `half_day` kategorisi;
      - segment takviminin istisnaları izlemesi.
    - `tests/unit/test_admin_calendar.py` (6): JWT, döngü + anında cache yenileme, doğrulama,
      yenileme hatası yazmayı bozmaz.
    - `test_monitor_checks.py` +3, `test_monitor_worker.py` +2 (gelecek yıl bayram yok → uyarı;
      kontrol çökmesi guarded).
    - `test_job_heartbeat.py`: beklenen yeni job listesine `refresh_calendar_overrides`.
    - `tests/integration/test_calendar_integration.py` (4, gerçek dev DB, rollback): boş tablo,
      repository upsert/delete + refresh, CHECK kısıtı, admin API uçtan uca (httpx ASGI).
  - Diğer:
    - `main.py` CORS `allow_methods`'a `DELETE` eklendi.
    - `docs/ops.md` "Takvim" bölümü + `calendar_package` alarm satırı.
    - `.env.example` Faz 2 bölümü (yeni değişken yok; `SEGFC_EXTRA_HOLIDAYS` belgelendi).
    - `CLAUDE.md` güncellendi.
- **Davranış değişikliği (reviewer notu 2) — açıkça:**
  - **Bugün production'da `is_holiday()` her zaman `False`.** Eski imajla doğrulandı:
    ```
    $ docker run --rm --entrypoint python traffic-api:pinned-test -c "…"
    CSV imajda var mı: False
    {'2025-10-29': False, '2026-10-29': False, '2027-01-01': False}
    ```
  - **Faz 2 sonrası resmi tatil ve Ramazan/Kurban arifelerinde `TATİL=1`**; 12 lokasyonun
    tahminleri o günlerde değişecek. Modeller TATİL özelliğiyle eğitildi, beklenen davranış bu.
  - Önümüzdeki 12 ayda etkilenen 15 gün: 2027-01-01, 03-08 (arife), 03-09..11, 04-23, 05-01,
    05-15 (arife), 05-16..19, 07-15, 08-30, 10-29.
  - **İlk etkilenen gün 2027-01-01.** Öncesi/sonrası karşılaştırma:
    - Kod: `PredictionService.generate_predictions_for_location`'ın recursive döngüsünün
      aynısı, gerçek model artefaktları (`models_saved/lightgbm/*_1.0.0`).
    - `now` = 2026-12-31 21:00 UTC (İstanbul 1 Ocak 00:00).
    - Geçmiş: lokasyon CSV'lerinden gerçek 2025-11-20..27 haftası, 399 gün (7'nin katı) ileri
      kaydırılmış.
    - Hava verisi yok. "Önce" = TATİL hep 0, "sonra" = yeni `is_holiday`.
    ```
    TATİL bayrağı (yeni): 111111111111111111111110 (adım 1..24; 24. adım 2 Ocak 00:00)
    FSM_AVRUPA — ufuk bazında (km/s)
    ufuk  hedef (İstanbul)     önce   sonra    fark
       1h 01-01 01:00         74.18   74.32   +0.15
       2h 01-01 02:00         83.44   83.19   -0.25
       3h 01-01 03:00         98.06   96.02   -2.03
       6h 01-01 06:00        104.19  101.33   -2.86
      12h 01-01 12:00         81.17   63.82  -17.35
      24h 01-02 00:00         62.84   79.29  +16.45

    lokasyon (24 adım)           ort |fark|  en büyük fark  tatil saatleri ort. önce → sonra
    FSM_AVRUPA                         9.36         +41.07     70.39 → 72.07
    FSM_AVRUPA_DONUS                   4.25         +13.85     91.74 → 96.03
    CAGLAYAN                           2.47          -9.32     62.85 → 61.80
    CAGLAYAN_DONUS                     4.77         +25.25     61.80 → 65.94
    D100_15TEMMUZ_AVRUPA               1.94          +8.94     60.35 → 60.08
    D100_15TEMMUZ_AVRUPA_DONUS         1.59          -5.48     74.16 → 74.12
    D100_KARTAL                        3.79         +26.85     75.70 → 79.31
    D100_KARTAL_DONUS                  4.46         +16.89     65.29 → 63.82
    D100_KOZYATAGI                     3.09          +6.80     63.30 → 64.98
    D100_KOZYATAGI_DONUS               2.02          +6.74     64.27 → 64.33
    KUMKAPI                            4.60         +17.33     47.48 → 50.94
    KUMKAPI_DONUS                      0.83          -1.80     58.45 → 57.99
    ```
  - Tatil saatlerinin ortalamasında 12 lokasyonun 6'sı hızlanıyor (+1.7…+4.3 km/s), 3'ü
    neredeyse aynı (|fark| < 0.3), 3'ü hafif yavaşlıyor (−0.5…−1.5). Saat bazında yön karışık.
  - 24. adımda TATİL her iki koşuda da 0. Oradaki fark (FSM +16) recursive geri beslemeden
    geliyor: önceki adımların tahmini lag olarak kullanılıyor.
  - Rakamları bozan, önceden var olan bir sorun var (Faz 3.x'te ele alınacak):
    `make_prediction_row` saat/gün özelliklerini UTC `target_time`'dan hesaplıyor, modeller
    yerel saatle eğitildi.
  - Karşılaştırma bugünkü prod davranışını yansıtsın diye bu sorun bilerek düzeltilmeden
    koşuldu. Script: oturum scratchpad'i, repoya girmedi.
  - **Ek düzeltme (tz):** `prediction_service` UTC `target_time` veriyor. Eski kod bunun UTC
    tarihine bakıyordu: İstanbul'da 00:00–02:59 saatleri önceki günün tatil bilgisini alırdı.
    Artık İstanbul tarihi kullanılıyor.
- **Plandan sapmalar ve nedenleri:**
  1. **`is_holiday` 28 Ekim'i içermiyor.** Plan metninde arife tanımı 28 Ekim'i içeriyor ve
     `is_holiday` = "resmi tatil ∪ arife". Öte yandan reviewer notu 3 "eski CSV ile aynı /
     2025'in tüm günlerinde aynı sonuç" istiyor.
     - CSV'de 2025-10-28 yok. Eğitim verisini üreten `preprocess_locations` da 28 Ekim'i TATİL
       saymıyordu.
     - 28 Ekim'i katmak hem testi hem eğitim anlamını bozardı. 28 Ekim yine `is_half_day`'de.
     - Notun açık kanıt şartına uyan tek yorum bu olduğu için ayrıca sormadım; anlam
       değiştirilmek istenirse modellerin yeniden eğitilmesi gerekir.
  2. **`half_day` istisnasının TATİL'e etkisi:** yalnız dini arifede `is_holiday` True kalıyor.
     Başka bir güne girilen yarım gün istisnası, 28 Ekim gibi, TATİL'i değiştirmiyor.
     `holiday` istisnası TATİL=1, `workday` istisnası TATİL=0.
  3. **Worker yenilemesi ayrı bir job:** `refresh_calendar_overrides`, her saat :05. Reviewer
     "job ya da monitor adımı" bıraktı; job seçildi çünkü heartbeat/`job_stale` alarmı bedavaya
     geliyor. Registry 11'den 12'ye çıktı; mevcut 11 ad ve sıra aynı (kanıt aşağıda).
  4. **CORS'a `DELETE` eklendi.** Prod frontend'i API'ye `VITE_API_URL` ile cross-origin
     gidiyor; admin silme isteği preflight'ta takılırdı. Tarayıcıda 5173→8001 ile doğrulandı.
  5. **ruff (F,E9,B) için değişen dosyalardaki eski bulgular düzeltildi:**
     - `admin.py`'de `Depends` varsayılanları `Annotated[...]` stiline çevrildi (FastAPI'nin
       önerdiği stil, davranış aynı); `_verify_token`'da `raise … from None`.
     - `main.py`'de kullanılmayan `check_db_connection` import'u, `preprocess_locations.py`'de
       kullanılmayan `timedelta` import'u kaldırıldı.
  6. **Segment takvimi ayrıntıları:**
     - Gömülü 2025–2027 yedek liste `holiday_calendar`'a taşındı.
     - `half_day` artık `SEGFC_EXTRA_HOLIDAYS` günlerini de dışlıyor (önce yalnız paket
       tatillerini dışlıyordu).
     - `calendar_arrays` sabit 2024..bu yıl+2 aralığı yerine her yılı destekliyor.
  7. **Repository düzeltmesi:** entegrasyon testi, aynı session'da ikinci upsert'in identity
     map'ten eski nesneyi döndürdüğünü yakaladı; `populate_existing` ile düzeltildi. Admin API
     her istekte yeni session açtığı için kullanıcıya yansımazdı.
- **Yeni env değişkenleri:** yok. Saatlik yenileme ve 15 sn açılış timeout'u sabit;
  `.env.example`'a bilgi notu eklendi.
- **Migration'lar:** `0016_add_calendar_overrides` (idempotent).
- **Test çıktısı:**
  ```
  $ pytest tests/unit -q
  161 passed, 1 warning in 5.14s            (Faz 1 sonu: 122)
  $ REDIS_PORT=6380 REDIS_PASSWORD= pytest tests/integration -m integration -q
  tests/integration/test_calendar_integration.py ....
  tests/integration/test_monitor_integration.py ..
  6 passed in 0.82s
  $ git status --short | awk '{print $2}' | grep '\.py$' | xargs ruff check --select F,E9,B
  All checks passed!                        (değişen/yeni 18 .py dosyası)
  $ npx eslint --max-warnings 0 src/components/CalendarOverrides.jsx src/pages/AdminPage.jsx src/api.js
  ESLint: No issues found
  $ npx vite build   →  ✓ built in 598ms
  ```
  Mevcut 10 segment testi (`tests/unit/test_segment_forecast.py`) dosyaya dokunulmadan geçiyor
  (reviewer notu 4).
- **Kabul kriterleri kanıtı:**
  1. *Docker imajı içinde 2026-10-29 True, CSV olmadan.*
     `docker build -t traffic-api:faz2-check .` (exit 0), sonra:
     ```
     $ docker run --rm traffic-api:faz2-check python -c "…"
     datasets_for_preprocessing imajda var mı: False
     holidays paketi: True
     is_holiday(2026-10-29) = True
     is_holiday(2026-10-28T22:30Z) = True
     is_holiday(2027-01-01) = True
     DayInfo(date=datetime.date(2026, 10, 28), is_official_holiday=False, is_half_day=True, is_ramadan=False, is_holiday=False, name='28 Ekim (yarım gün)', override=None)
     {'Ramazan Bayramı': ['2035-12-01'], 'Kurban Bayramı': ['2035-02-18']}
     ```
  2. *Testler yeşil:* yukarıda.
  3. *Reviewer notu 5, dev'de 0015 → 0016:* zincir baştan koşmadı. `python -m src.scripts.migrate`:
     ```
     INFO  [alembic.runtime.migration] Context impl PostgresqlImpl.
     INFO  [alembic.runtime.migration] Will assume transactional DDL.
     INFO  [alembic.runtime.migration] Running upgrade 0015 -> 0016, Add calendar_overrides (elle girilen takvim istisnaları)
     INFO  [__main__] Şema güncel.
     ```
     - İdempotentlik: `alembic stamp 0015` + migrate yeniden koşuldu. Aynı tek satır çıktı,
       mevcut tabloda hata yok.
     - Üçüncü koşu yalnız "Şema güncel.".
     - `\d calendar_overrides` ve `pg_constraint` çıktısı: `pk_calendar_overrides PRIMARY KEY
       (date)`, `ck_calendar_overrides_kind CHECK (kind = ANY (ARRAY['holiday','half_day','workday']))`.
  4. *Canlı API (uvicorn :8001, dev DB, Redis 6380):*
     ```
     GET  → []                       POST → {"date":"2026-12-31","kind":"holiday","note":"yılbaşı köprüsü (test)",…,"package_name":null}
     POST kind=bridge → 422          tokensız GET → 401
     DB   → 2026-12-31|holiday|yılbaşı köprüsü (test)
     DELETE → {"deleted":"2026-12-31"}   tekrar DELETE → 404
     OPTIONS (Origin localhost:5173, DELETE) → access-control-allow-methods: GET, POST, DELETE
     ```
     - Açılışta "Takvim istisnaları yüklenemedi" uyarısı yok.
     - Admin panelinde (vite :5173) ekle/listele/sil akışı tarayıcıda denendi. 2026-10-29
       `workday` istisnasının "Paketin dediği" sütununda "Cumhuriyet Bayramı" görünüyor.
     - Test kaydı silindi, tablo boş.
  5. *Worker job + monitor:*
     ```
     INFO src.data.preprocessors.holiday_calendar: Takvim istisnaları yenilendi: 0 kayıt
     job:last_ok:refresh_calendar_overrides → {"at": "2026-12-16T10:42:00.980352+00:00", "duration_s": 0.1}
     run_checks (gerçek ayarlar): calendar_package level=None, check_error:calendar level=None, toplam 28 kontrol
     ```
  6. *Job adları (Faz 0/1 reviewer notu).* `main`'in geçici worktree'si ile karşılaştırıldı.
     - `python -m src.services.job_manager` çıktısındaki ilk 11 job adı `diff` ile aynı.
     - Sona `refresh_calendar_overrides  calendar_overrides tablosunu okuyup process içi takvim…
       Her saat :05` eklendi.
     - Ad sütunu 26 karaktere genişletildi; yeni ad 22'ye sığmıyordu.
     ```
     önce : ['cron:generate_predictions', …, 'cron:monitor_system', 'cron:daily_summary']                        (11)
     sonra: ['cron:generate_predictions', …, 'cron:monitor_system', 'cron:daily_summary', 'cron:refresh_calendar_overrides']
     ```
  7. *Dev ortamı:*
     - 6379'daki `morfy-redis` ve `morfyapi-dev-redis-1`'e dokunulmadı.
     - Tüm komutlar `REDIS_PORT=6380 REDIS_PASSWORD=` ile koştu (yerel `.env` tuzağı, Faz 1
       risk 1).
     - Açılan `traffic_timescaledb` / `traffic_redis`, uvicorn ve vite iş bitince durduruldu.
- **Canlıya alırken yapılacak tek seferlik işler:**
  1. Deploy'da `migrate` servisi 0016'yı kendisi uygular. Elle iş yok; log'da yalnız
     `Running upgrade 0015 -> 0016` görülmeli.
  2. Deploy sonrası, isteğe bağlı: admin paneli → Ayarlar → Takvim istisnaları sayfası açılıyor
     ve liste boş görünüyor olmalı.
  3. Bilinen bir köprü günü / idari izin ilan edilirse oradan girilir (deploy gerekmez).
- **Açık kalan riskler:**
  1. **Tahminler tatillerde değişecek** (yukarıdaki davranış değişikliği). Saat/gün özellikleri
     UTC'den hesaplandığı için (Faz 3.x) tatil etkisinin saat dağılımı da kaymış durumda. Faz 3
     o düzeltmeyi yapınca 2027-01-01 karşılaştırması yeniden koşulmalı.
  2. **Paketin ileri yıl bayramları "(tahmini)".** Diyanet ilanı 1 gün farklı olursa o gün elle
     istisna girilmeli. `calendar_package` alarmı yalnız bayramın hiç dönmediği durumu yakalar,
     1 günlük kaymayı yakalayamaz.
  3. **Worker'da istisna gecikmesi en fazla 1 saat** (API anında). Saat başı :00'da çalışan
     `generate_predictions`, :05'teki yenilemeden önce koşar; yeni istisna en geç bir sonraki
     saatin tahminine yansır.
  4. `holidays` sürümü `constraints.txt`'te sabit (0.111). Paket ileride Türkiye kurallarını
     değiştirirse sürüm yükseltmesi testlerle doğrulanmalı (`test_matches_legacy_2025_csv…`,
     `test_half_days_match_package_half_day_category`).
