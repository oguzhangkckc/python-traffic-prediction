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
  Tüm yeni env değişkenlerini `.env.example`'a açıklamasıyla ekle.
- Sır (token, şifre) asla repoya girmez.
- Arşiv güvenlik prensipleri (`TODO.md` başı) **değiştirilemez**; Faz 4 bunları güçlendirir.
- Her faz testleriyle gelir: DB gerektirmeyen birim testleri `tests/unit/`, DB gerektirenler
  `tests/integration/` (dev compose ile; `pytest -m integration`). Çalıştır:
  `pytest tests/unit -q` ve değişen dosyalarda `ruff check`.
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
- [ ] `Notifier` arayüzü + iki uygulama:
  - **Telegram** (birincil): `NOTIFY_TELEGRAM_BOT_TOKEN`, `NOTIFY_TELEGRAM_CHAT_ID`. httpx ile
    `sendMessage`, 10 sn timeout, 3 deneme.
  - **E-posta** (opsiyonel): `NOTIFY_SMTP_HOST/PORT/USER/PASSWORD/FROM/TO`.
  - Hiçbiri tanımlı değilse no-op + açılışta tek seferlik `logger.warning`.
- [ ] Seviyeler: `info`, `warning`, `critical`. Mesaj formatı: emoji + başlık + kısa detay +
      ilk görülme zamanı (İstanbul saati).
- [ ] **Tekrar bastırma:** aynı `alert_key` için Redis'te `alert:state:{key}` tutulur;
      `warning` en fazla 6 saatte bir, `critical` en fazla 1 saatte bir tekrar gönderilir.
- [ ] **Düzelme mesajı:** daha önce açık olan bir alarm koşulu düzeldiğinde
      "✅ düzeldi (süre: X dk)" mesajı gönderilir ve state silinir.
- [ ] `NOTIFY_ENABLED=true|false` ana anahtarı.

### 1.2 Job sağlık kaydı (heartbeat)
- [ ] `JobDefinition`'a `max_silence: timedelta` alanı ekle (örn. `collect_segment_traffic`: 10 dk,
      `archive_segment_traffic`: 3 saat, `generate_predictions`: 2 saat, günlük job'lar: 26 saat,
      haftalık: 8 gün).
- [ ] `JOB_REGISTRY`'deki her fonksiyonu saran bir decorator: başarıda
      `job:last_ok:{name}` (ISO zaman + süre), hatada `job:last_err:{name}` (zaman + kısa hata)
      Redis'e yazar; exception'ı yutmaz (ARQ davranışı korunur). Mevcut job'lar içeride hatayı
      yakalayıp `return` ediyor (`collect_segment_traffic` gibi): bunlar başarısızlıkta
      **exception fırlatacak ya da açıkça `False` dönecek** şekilde düzenlenmeli ki decorator
      başarısızlığı görebilsin.

### 1.3 `monitor_system` job'u (her 5 dk)
Yeni dosya `src/services/monitor_worker.py`. Her kontrol bağımsız (biri hata verirse diğerleri
çalışır), sonuçlar `alert_key` ile bildirim katmanına gider.
- [ ] **Veri tazeliği:** `max(segment_traffic.collected_at)` 10 dk'dan eskiyse `critical`
      (`data_stale`).
- [ ] **Donmuş TKM verisi:** `max(data_date)` son 20 dk'dır değişmiyorsa `warning`
      (`tkm_frozen`) — API cevap veriyor ama veri güncellenmiyor durumu.
- [ ] **Format değişikliği / kayıt düşüşü:** `collect_segment_traffic` her çalıştırmada kayıt
      sayısını ve atlanan (parse edilemeyen) kayıt sayısını Redis'e yazsın
      (`tkm:last_count`, `tkm:last_skipped`). Kayıt sayısı son 24 saatin medyanının %50'sinin
      altına düşerse veya atlanan oranı > %5 ise `critical` (`tkm_schema`).
- [ ] **Job heartbeat:** her job için `now - last_ok > max_silence` ise `warning`; 2×'i aşarsa
      `critical` (`job_stale:{name}`).
- [ ] **Arşiv:** `archive_state`'te `failed` sayısı > 0 → `warning`; en eski arşivlenmemiş saat
      6 saatten eski → `warning`, 72 saatten eski → `critical` (`archive_backlog`);
      `retry_count > 3` olan saat → `critical`.
- [ ] **Disk:** `shutil.disk_usage('/var/lib/traffic-archive')` ve
      `pg_database_size(current_database())` + DB volume kullanımı; %80 → `warning`,
      %90 → `critical` (`disk`).
- [ ] **Tahmin tazeliği:** `predictions` tablosunda son `created_at` 2 saatten eskiyse `warning`.
- [ ] **Sır son kullanma tarihleri:** `SECRET_EXPIRY_<AD>=YYYY-MM-DD` biçimindeki tüm env'leri
      oku (örn. `SECRET_EXPIRY_GHCR_PAT`, `SECRET_EXPIRY_B2_KEY`); 30 gün kala `warning`,
      7 gün kala `critical`.

### 1.4 Dış "ölü adam anahtarı" (zorunlu)
Pi tamamen kapanırsa ya da worker ölürse içeriden alarm gönderilemez.
- [ ] `HEALTHCHECK_PING_URL` env'i (healthchecks.io ücretsiz plan önerilir). `monitor_system`
      her başarılı turda bu URL'ye GET atar; `critical` alarm varken `<url>/fail` atar.
- [ ] `docs/ops.md`'ye kurulum adımlarını yaz: healthchecks.io'da 5 dk periyot / 15 dk tolerans,
      Telegram entegrasyonu. Ayrıca UptimeRobot (ücretsiz) ile
      `https://traffic.oguzhangokcekoca.com/api/v1/health` HTTP + SSL sertifika süresi takibi.

### 1.5 Günlük özet (her gün 09:00 İstanbul = 06:00 UTC)
- [ ] Telegram'a tek mesaj: son 24 saatte toplanan snapshot sayısı ve kapsama (%), arşivlenen
      saat / eksik saat, disk kullanımı, açık alarmlar, (Faz 5/6'dan sonra) dünkü tahmin doğruluğu.

### 1.6 `/api/v1/health` genişletme (geriye uyumlu)
- [ ] Mevcut alanlar aynen kalsın; ekle: `data_age_seconds`, `archive_backlog_hours`,
      `open_alerts` (sayı), `jobs` (ad → son başarı zamanı). Veri 10 dk'dan eskiyse
      `status="degraded"`. Sorgular hafif olmalı (Redis'ten oku, monitor job'u yazsın).

### 1.7 Testler
- [ ] Birim: tekrar bastırma ve düzelme mantığı (sahte saat), her kontrolün eşik mantığı
      (fixture verisiyle), bildirim kanalı yokken no-op.
- [ ] Entegrasyon (dev): toplayıcıyı durdur (`TKM_BASE_URL`'i geçersiz yap) → 15 dk içinde
      `data_stale` alarmı; geri al → düzelme mesajı.

**Kabul kriterleri:** yukarıdaki entegrasyon senaryosunun log/mesaj kanıtı; aynı alarm 1 saat
içinde tekrar gönderilmiyor; env yokken sistem hatasız çalışıyor; health endpoint yeni alanları
dönüyor ve eski istemciler bozulmuyor.

---

## Faz 2 — Otomatik takvim (tatil, arife, Ramazan, elle istisnalar)

Bugün `tr_holidays_official_and_religious.csv` yalnızca 2025'i kapsıyor ve `.dockerignore`
`datasets_for_preprocessing/`'i dışladığı için production'da `is_holiday()` **her zaman False**.

- [ ] 2.1 `src/data/preprocessors/holiday_calendar.py`'yi yeniden yaz — **tek takvim kaynağı**:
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
- [ ] 2.2 `src/segment_forecast/calendar.py` kendi tatil listesini tutmasın; `holiday_calendar`'ı
      kullansın (gömülü 2025–2027 listesi yalnızca paket import edilemezse yedek olarak kalabilir).
- [ ] 2.3 **Elle istisnalar (opsiyonel, deploy gerektirmez):** migration ile
      `calendar_overrides(date DATE PK, kind VARCHAR(20) CHECK IN ('holiday','half_day','workday'), note TEXT, created_at)`.
      Admin API: `GET/POST/DELETE /api/v1/admin/calendar-overrides` (mevcut JWT korumasıyla) ve
      admin panelde basit bir liste/form. Takvim bu tabloyu 1 saatlik cache ile okur; istisna
      paket sonucunun önüne geçer. (Hükümetin sonradan ilan ettiği köprü günleri / idari izinler için.
      Sistem bu tablo boşken de tam çalışır.)
- [ ] 2.4 `monitor_system`'e kontrol: önümüzdeki yıl için paket hiç dini bayram dönmüyorsa
      `warning` ("holidays paketi güncellenmeli").
- [ ] 2.5 Eğitim scriptleri (`preprocess_locations.py`, `train_model.py`, notebook'lar dışındaki her
      yer) aynı modülü kullansın; CSV yalnızca notebook'lar için kalabilir.
- [ ] 2.6 Testler: 2026 bilinen tarihleri (20–22 Mart, 27–30 Mayıs, 29 Ekim), 2026 arifeleri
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
