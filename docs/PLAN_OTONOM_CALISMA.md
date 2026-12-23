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
| 4a / 4b | Arşiv güvenliği (4a: kurtarma, indirme yolu, koşullu silme; 4b: restore drill, şema yedeği) | B2 bozulursa 10 günde veri sessizce siliniyor | 1 |
| 5 | Lokasyon modellerinin otomatik yeniden eğitimi | Modeller 2025 verisiyle bir kez eğitilmiş, hiç güncellenmiyor | 2, 3 |
| 5b | En iyi tahminci (şampiyon / challenger / profil), sızıntısız değerlendirme | Faz 5'in ilk Pi turu: in-sample şampiyon, parça günlere duyarlı karar | 5 |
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
    - **`is_holiday(d)` geriye uyumluluk için = resmi tatil ∪ Ramazan/Kurban arifesi** (eski CSV
      dini arife günlerini de `TATİL=1` sayıyordu; mevcut modellerin eğitim anlamı korunur).
      **28 Ekim `is_holiday`'e girmez**, yalnız `is_half_day`'dir: 2025 CSV'sinde ve eğitim
      verisinde 28 Ekim `TATİL=0` (reviewer onayı, Faz 3 başı).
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

- [x] 3.1 **15 dk özet job'unu bağla** (patch'ten): `aggregate_segment_bins` →
      `JOB_REGISTRY` (dakika `{1,16,31,46}`, `max_silence` 30 dk), worker startup'ta son 6 saatlik
      catch-up (`segment_forecast_startup` içindeki aggregate kısmı). Dev'de Postgres'e karşı
      SQL'in çalıştığını ve DuckDB tarafıyla aynı sonucu verdiğini bir entegrasyon testiyle doğrula
      (aynı ham satırlar → aynı medyan/sınıf).
- [x] 3.2 *(3a: migration, mevcut 4 eşleme ve DB'den okuma; 3b: kalan 8 lokasyon + 15 Temmuz düzeltmesi, migration 0019)*
      **Eşlemeyi DB'ye taşı:** migration ile `traffic_locations`'a
      `segment_ids INTEGER[]`, `segment_bearing REAL`, `mapping_updated_at TIMESTAMPTZ`.
  - Mevcut 4 eşlemeyi migration'da yaz.
  - Kalan 8 lokasyon için `src/scripts/find_nearest_segments.py`'yi genişlet: her lokasyon için
    ±200 m içindeki aday segmentleri, yön açısı (bearing) ve son 24 saatlik ortalama hızlarıyla
    listeleyen bir tablo bas. **Gidiş/dönüş yönü tek seferlik kullanıcı onayı gerektirir:**
    Faz Raporu'na aday tabloyu koy, kullanıcı onayladıktan sonra seçilenleri migration'a yaz.
    (Bu, planın tek elle adımıdır ve bir kez yapılır.)
  - `LOCATION_SEGMENT_MAP` kullanan her yer (`traffic.py`, `predictions.py` /comparison)
    DB'den okusun (process içi cache, 10 dk).
- [x] 3.3 *(3b; zamanlama günlük 05:00, bkz. Faz 3b adım 2 sapma 1)*
      **Eşlemenin kendini koruması:** `sync_location_segments` job'u (haftalık geometri
      senkronundan 30 dk sonra + günlük 05:00): her lokasyonun segmentleri `segment_geometry`'de var mı
      ve son 24 saatte verisi var mı? Yoksa saklı `segment_bearing` ile ±45° uyumlu, en yakın
      (≤ 200 m) veri gelen segmente yeniden eşle, `mapping_updated_at`'i güncelle ve
      **`warning` alarmı gönder** (eski → yeni ID). Uygun aday yoksa eşlemeyi silme, `critical` gönder.
- [x] 3.4 **Saatlik lokasyon ölçümü:** `materialize_location_measurements` job'u (her saat :05):
      bir önceki tam saatin 4 bin'i için, lokasyonun segmentlerinin hız medyanlarının ortalaması →
      `traffic_measurements` upsert (`time` = saat başı UTC, `source='tkm_segment'`,
      `direction` mevcut etiketlerle, `vehicle_count` NULL). Saatteki geçerli bin < 2 ise yazma.
      Startup'ta son 48 saat için catch-up.
- [x] 3.5 **Geçmişi doldurma (backfill) CLI:**
      `python -m src.scripts.backfill_location_measurements --from 2026-06-01 [--to ...]`
      — kaynak: 15 dk bin deposu (`SEGFC_BINS_DIR`, Faz 0'daki `ingest`/`ingest-b2` ile
      arşivden üretilir), yoksa `segment_traffic_15m`. Idempotent. Faz 5'in eğitim verisi buradan gelir.
- [x] 3.6 **`PredictionService` düzeltmesi:**
  - Tahminlerin lag geçmişi olarak kullanıldığı dal **kaldırılsın**. Kaynak yalnızca
    `traffic_measurements` (gerçek ölçüm).
  - Son gerçek ölçüm `PREDICTION_MAX_DATA_AGE_HOURS` (varsayılan 3) saatten eskiyse: yine üret
    ama profil/seasonal fallback ile, `confidence` düşük (örn. 0.3) ve API'de
    `degraded: true` alanıyla; `monitor_system` bunu `warning` olarak raporlasın.
  - `fill_gap.py` artık kullanılmıyor → başına deprecation notu ekle (silme).
- [x] 3.7 **Saat dilimi düzeltmesi:** `TrafficFeatureEngineer` hem `prepare_dataframe` hem
      `make_prediction_row` içinde takvim özelliklerini (saat, haftanın günü, ay, gün, seasonal_mean
      anahtarı) tz'li zamanı `Europe/Istanbul`'a çevirip hesaplasın; naive zaman gelirse yerel kabul
      etsin (eski CSV ile uyum). Birim testi: aynı an için UTC tz'li ve yerel naive girişin aynı
      özellik satırını ürettiğini doğrula. (Mevcut modeller yerel saatle eğitildiği için bu düzeltme
      onları bozmaz, düzeltir.)
- [x] 3.8 **Kaynak farkı notu:** mevcut 12 model İBB dedektör hızlarıyla eğitildi; canlı veri TKM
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

**Prod'da gerçekleşen (2026-12-16 tespiti):**
- `archive_segment_traffic` her tur en eski 3 başarısız saate takıldı (head-of-line blocking).
- 0012'nin retention'ı 2026-08-11 → 2026-11-13 arasını sildi. `archive_state`'te 285 `failed` saat
  kaldı; yerel parquet'leri `/var/lib/traffic-archive/exports`'ta duruyor olabilir.
- B2'nin native indirme host'ları (f00X) BTK engelli; backfill her gün 600 sn takılıyor.

**Bölünme (kullanıcı kararı, 2026-12-17):**
- **Faz 4a:** aşağıdaki 4a.1–4a.11 + 4.1 + 4.2 + 4.3'ün backlog/failed/retry kısmı.
- **Faz 4b:** 4.4 restore drill, 4.5, 4.3'ün rclone auth/kota kalıbı ve 4.6 (B2 403 kota sınıflandırması).

- [x] 4a.1 **Kurtarma** (`recover_archive`, her saat :50; CLI `src.scripts.archive.recover`):
      bitmemiş ve DB'de verisi kalmamış saatler için yerel parquet sha256 ile tutuyorsa → yükle →
      doğrula → verified → cleaned. B2'de aynı nesne zaten varsa (listelemedeki boyut + SHA-1,
      indirmeden) yüklemeden verified. Tur başına `ARCHIVE_RECOVERY_HOURS_PER_RUN`. Bir ortamda ilk
      tur yalnız dry-run raporu gönderir.
- [x] 4a.2 Terminal durum **`lost`**: DB'de verisi, yerel kopyası ve B2 nesnesi olmayan saat; tek
      mesajda kayıp aralık özeti. Arşivleyici, kurtarma ve izleme `lost`'u bitmiş sayar.
- [x] 4a.3 **Head-of-line blocking yok:** her tur önce vadesi gelmiş en yeni saat, kalan bütçeyle en
      eskiler. Başarısız saatler `retry_count`'a göre 1, 2, 4 … saat (üst sınır 24) bekler.
- [x] 4a.4 **Monitor:** `archive_backlog` yalnız DB'de verisi olan arşivlenmemiş en eski saatten;
      `lost` hiçbir kontrole girmez; kurtarma bekleyenler ayrı warning (`archive_recovery_pending`).
- [x] 4a.5 = 4.1 (aşağıda).
- [x] 4a.6 **Tek rclone komut tabanı** (`src/infrastructure/rclone.py`): ağ bayrakları +
      `ARCHIVE_RCLONE_EXTRA_ARGS`. `segment_forecast/ingest.py` da kullanıyor; indirme ≤ 120 sn/gün.
- [x] 4a.7 **Ayrı indirme remote'u** `ARCHIVE_DOWNLOAD_REMOTE` (boşsa `ARCHIVE_B2_REMOTE`): içerik
      indiren her yol bunu kullanır; yükleme/doğrulama/listeleme `ARCHIVE_B2_REMOTE`'ta. Sebep: BTK.
- [x] 4a.8 **İndirme devre kesici:** arka arkaya 2 indirme hatası → B2 indirme yolu 24 saat kapalı +
      tek warning.
- [x] 4a.9 **B2 erişim kontrolü** (monitor, 6 saatte bir): yükleme remote'unda listeleme + indirme
      remote'undan son saatlik `manifest.json`, 30 sn; başarısızsa `b2_access` warning.
- [x] 4a.10 **Yerel kopya süresi** `ARCHIVE_LOCAL_KEEP_DAYS` (35); disk %80'i aşarsa yalnız
      verified kopyalar en eskiden erken. Backfill kaynak sırası: 15m → bin deposu → yerel arşiv →
      indirme remote'u (devre kesici açık değilse).
- [x] 4a.11 `docs/ops.md`: BTK engeli, `b2s3` remote'u, anahtar yenileme, bin deposunu Pi dışında üretme.

- [x] 4.1 **Koşullu yedek silme** (Faz 4a; migration `0018`): native policy'yi kaldıran migration
      (`remove_retention_policy('segment_traffic', if_exists => TRUE)`) + yerine
      `enforce_retention_backstop` job'u (her saat :40):
  - `ARCHIVE_BACKSTOP_DAYS` (varsayılan 10) günden eski saatler için: saat `verified/cleaned` ise
    **veya** yerel parquet export'u diskte duruyor ve sha256'sı `archive_state` ile uyuşuyorsa
    → silinebilir (drop_chunks / satır DELETE, mevcut `cleanup.py` mantığı).
  - Değilse **silme**, `critical` alarm.
  - **Acil durum:** disk kullanımı `ARCHIVE_EMERGENCY_DISK_PCT`'yi (varsayılan 90) aşarsa:
    önce o saatleri yerel parquet'e export etmeyi dene (mevcut `exporter`), başarılıysa sil;
    export da yapılamıyorsa en eski saati sil ve `critical` alarmda hangi saatin kaybolduğunu yaz.
- [x] 4.2 (Faz 4a) Upload/verify başarısız olduğunda yerel parquet'in silinmediğini doğrulayan test yaz;
      retry yolunun DB'den yeniden export etmek yerine **önce mevcut yerel dosyayı** kullanmasını sağla
      (DB'deki satırlar o sırada silinmiş olabilir).
- [x] 4.3 Faz 1 arşiv kontrollerini bu yeni durumlara göre bağla (backlog yaşı, `failed`,
      `retry_count > 3`, rclone çıktısında auth/kota hatası kalıbı → `critical`).
      Faz 4a backlog/failed/retry kısmını yaptı. **Faz 4b:** auth/kota kalıbı (ör. "Class B cap
      exceeded", 401) → `critical`. *(Faz 4b talimatı: yetki → critical; kota → warning, iki 00:00 UTC
      sıfırlamasından sonra da sürüyorsa critical. `rclone.classify_rclone_error`.)*
- [x] 4.4 **Haftalık geri yükleme tatbikatı** (`restore_drill`, Pazar 04:00): rastgele bir `verified`
      saati B2'den indir, sha256 + satır sayısını `archive_state` ile karşılaştır, `pyarrow` ile oku;
      uyuşmazlıkta `critical`. (TODO.md'deki "DR drill" maddesini karşılar.)
      **Faz 4b:** Pi'de, worker'da çalışır ve indirmeyi `ARCHIVE_DOWNLOAD_REMOTE` ile yapar
      (BTK engeli; GitHub Actions gerekmez). Bir dosya en fazla birkaç MB; B2 günlük indirme kotasını
      zorlamaz.
- [x] 4.5 (**Faz 4b**) `backup_schema_metadata`'yı genişlet: `traffic_locations`, `model_registry`,
      `weather_data`, `calendar_overrides`, `traffic_measurements` (yalnızca `source='tkm_segment'`)
      tabloları da haftalık parquet olarak B2'ye.
- [x] 4.6 (**Faz 4b**) B2'nin 403 "cap exceeded" yanıtlarını (günlük indirme / Class B kotası) ayrı
      sınıflandır: indirme devre kesicisi (`b2_download_breaker`) ve `b2_access` kontrolü bu durumda genel
      indirme hatası yerine **"B2 günlük kotası doldu"** desin (kota günlük sıfırlanır; anahtar/ağ sorunu
      değildir). 2026-12-17'de Mac'teki Nisan–Temmuz `ingest-b2` indirmesi bu yüzden 403 aldı: rclone'un
      S3 yolunda HeadObject gövdesiz `403 Forbidden` döndü, listeleme (Class C) çalışmaya devam etti.
      Gövdesiz 403'te kota ile yetki hatasını ayırmak için "listeleme çalışıyor + indirme 403" birleşimi
      ya da GET yanıt gövdesindeki hata kodu kullanılır.

**Kabul kriterleri (4a):** testlerde: arşiv başarısızken 10 günü geçen saat silinmiyor; yerel export
varken siliniyor; disk acil durumu yolu; migration idempotent; en eski 3 saat sürekli başarısızken
yeni saatler arşivleniyor; kurtarma dry-run raporu. Prod'da kurtarma bittikten sonra açık arşiv
alarmı kalmamalı.
**Kabul kriterleri (4b):** `restore_drill` Pi'de bir kez başarıyla çalışmış; B2'nin 403 kota yanıtı testte
"B2 günlük kotası doldu" mesajı üretiyor (genel indirme hatası değil).

---

## Faz 5 — Lokasyon modellerinin otomatik yeniden eğitimi

Modeller 2025 dedektör verisiyle bir kez eğitilip imaja gömülmüş; hiçbir zaman güncellenmiyor ve
canlı doğrulukları ölçülmüyor.

> **Eğitim verisi notu (Faz 3b sonrası, 2026-12-18).**
>
> **Durum:** bugünkü 12 model 2025 İBB dedektör verisiyle eğitildi, ama canlı girdi artık TKM
> segmentlerinden geliyor ve iki kaynak arasında seviye farkı var
> (`docs/reports/yon_dogrulama.md`):
> - Kumkapı gidiş akşam TKM'de 27 km/s, dedektörün 2025'teki en düşüğü 52. Model akşamları
>   ~25 km/s yüksek tahmin eder.
> - Kartal dönüş gece TKM'de ~100 km/s, dedektörde 75–86.
>
> **Faz 5 yeniden eğitimi:**
> - **Kaynak:** hedef ve girdiler yalnız `source='tkm_segment'` geçmişinden gelir (2026-11-14'ten
>   beri var; bin deposu + `traffic_measurements`). Hava ve takvim 5.1'deki gibi.
> - **2025 dedektör verisi** eğitim setine doğrudan karıştırılmaz. Kullanılacaksa kaynak
>   göstergesiyle ya da seviye kalibrasyonuyla kullanılır, o da yalnız backtest'te fayda
>   gösterirse.
> - **Devreye alma şartı:** yeni model, son 2 haftalık TKM hedefli backtest'te hem mevcut
>   modelden hem mevsimsel profilden daha iyi olmadan devreye girmez. Sonuç lokasyon başına
>   rapora yazılır.
>   - Bu, 5.3'teki "son 7 gün" penceresinin ve "seasonal baseline'dan kötü değilse" şartının
>     yerine geçer.
>   - 5.3'ün "champion'dan en az %2 iyi" eşiği ayrıca geçerli.
> - **Öncelik:** Kumkapı ve Kartal (seviye farkı en büyük).

- [x] 5.1 **DB'den eğitim:** `train_model.py`'ye `--source db` (varsayılan) ekle: veri
      `traffic_measurements` (`source='tkm_segment'`), hava Open-Meteo Archive (mevcut
      `preprocess_locations.py` fonksiyonları, `weather_cache` ile), takvim Faz 2 modülünden.
      `--source csv` eski yol olarak kalsın.
  - **Derin geçmiş kendiliğinden dolsun (Faz 3b'de eklenen not):** 3a'nın
    `backfill_location_measurements` job'u yalnız son 8 günü dolduruyor. 5.3'ün "≥ 28 gün
    `tkm_segment`" şartı için retrain job'u yetersiz geçmiş gördüğünde eksik günleri arşivden
    geriye doğru doldurmalı. Kaynak sırası: bin deposu (`SEGFC_BINS_DIR`) → B2 ham arşivi
    (`ingest_from_b2`). B2'den çalıştırma başına sınırlı sayıda gün çekilir; aynı Redis işareti
    (`backfill:b2_tried:<gün>`) ve Pi limitleri (`SEGFC_DUCKDB_*`, `SEGFC_TMP_DIR`) kullanılır.
    Mevcut `location_measurements.backfill_missing(lo, hi, …)` pencere aldığı için yeniden
    kullanılabilir. Böylece Faz 5 de elle adım gerektirmez. Geçmiş tamamlanana kadar lokasyon
    "atlandı (geçmiş X/28 gün)" diye raporlanır. Haftalık retrain'de günlük bütçe yavaş
    kalırsa, istenen geniş pencereyi saatlik backfill job'unun B2 bütçesiyle doldurmak da
    seçenek; tasarım Faz 5'te.
- [x] 5.2 **Model deposu kalıcı volume'de:** prod'da `MODELS_DIR=/var/lib/traffic-archive/models`
      (worker ve api için; api'ye volume'ü salt okunur bağla). `model_loader` önce bu dizine, yoksa
      imajdaki `models_saved/`'e baksın. Aktif sürüm `model_registry.is_active`'ten okunsun;
      process cache'i registry'deki sürüm değişince yenilensin (restart gerekmesin).
- [x] 5.3 **`retrain_location_models` job'u** (haftalık, Pazar 02:00 UTC, `max_silence` 8 gün):
  - Lokasyonda ≥ 28 günlük `tkm_segment` verisi yoksa atla (rapora yaz).
  - Challenger: son 7 gün hariç eğit; son 7 gün üzerinde canlıdaki gibi **recursive** 1h ve 24h
    MAE hesapla; champion'ı aynı pencerede değerlendir (champion CSV ile eğitilmişse karşılaştırma
    yine aynı TKM verisi üzerinde yapılır).
  - Challenger MAE'si champion'dan en az %2 iyiyse (ve seasonal baseline'dan kötü değilse) tüm
    veriyle yeniden eğit, kaydet, registry'de aktif yap. Değilse champion kalır.
  - Lokasyon başına son 3 sürüm saklanır; `python -m src.scripts.rollback_model --location X`
    CLI'si önceki sürüme döner.
  - Sonuç özeti Telegram'a (`info`), hata `warning`; 2 hafta üst üste başarısızlık `critical`.
- [x] 5.4 **Canlı doğruluk:** yeni tablo `location_forecast_metrics (date, location_id, horizon_hours, n, mae_kmh, model_version)`;
      günlük job dünkü 1h/6h/24h tahminlerini gerçekleşenle karşılaştırır. Günlük özete eklenir;
      7 günlük MAE önceki 4 haftanın ortalamasından %25 kötüleşirse `warning`.
  - *(Faz 3b notu)* Kartal (`D100_KARTAL`/`_DONUS`) ve Kumkapı (`KUMKAPI`/`_DONUS`) özette ayrıca
    raporlansın: iki yönün canlı MAE'si ve takaslı eşlemeyle hesaplanan MAE (`location_guard.swap_check`).
    İkisi de kötüyse `warning`. Bugün bu kontrolü `sync_location_segments` 24 sa ufkuyla yapıyor
    (`location_swap:*`). Yeniden eğitimden sonra model eşlenen yönün kendi verisini öğreneceği için
    karşılaştırma eğitim verisinin (İBB dedektörü) profiline karşı yapılmalı; yeni modele karşı
    takas görünmez.
  - *(Faz 3b review notu)* Modeller lokasyon başına (`models_saved/lightgbm/lightgbm_<KOD>_1.0.0`).
    Repoda 12 lokasyonun hepsinin modeli var: 2025 İBB dedektör verisiyle eğitildi, git'te
    a6db92c'den (2026-05-17) beri, `COPY . .` ile imaja giriyor. `generate_predictions` tüm aktif
    lokasyonlar için koşuyor. Review'daki "8 yeni lokasyonun modeli yok, tahmini yok" bilgisi bununla
    çelişiyor; Pi'de doğrulanmalı (`SELECT location_id, count(*) FROM predictions WHERE created_at >
    now() - interval '1 day' GROUP BY 1`). 0019'dan önce bu 8 lokasyonun `tkm_segment` ölçümü yoktu:
    tahminleri degraded'dı (seasonal), takas kontrolünün eşleşen satırı da yoktu (n=0). Kontrol
    7 günde ≥ 72 saat ister, bu yüzden deploy'dan sonraki ~3 gün n < 72 ile pasif: alarm da resolve
    da yok.
  - Bugünkü modeller dedektörle eğitildiği için takas kontrolü şimdilik bağımsız bir referansa karşı
    çalışıyor. Yeniden eğitim aynı eşlemenin TKM geçmişiyle yapılınca kontrol yalnız **sonradan**
    olan takası yakalar; ilk eşlemenin yanlışlığını model öğrenir. İlk eşleme için bağımsız referans:
    `src/scripts/check_mapping_direction.py`. Bu betik 2025 dedektör profilini güncel eşlemenin
    profiliyle düz ve takaslı karşılaştırır (hafta içi saatlik şekil = sabah/akşam zirvesinin hangi
    yönde olduğu, karşı yönle r/MAE). Rapor: `docs/reports/yon_dogrulama.md`; 2026-12-18 itibarıyla
    takas şüphesi yok. 5.3'te yeni eşleme ya da yeniden eğitimden önce bu betik koşulsun; takas
    şüphesi çıkan çiftte challenger terfi etmesin.
- [x] 5.5 Bellek/süre: 12 lokasyon × birkaç bin satır küçük; job worker içinde sırayla çalışabilir.
      Süreyi raporla.

**Kabul kriterleri:** dev'de backfill edilmiş veriyle job champion/challenger kararını doğru veriyor
(sahte modellerle birim testi + gerçek koşu logu); yeni sürüm restart olmadan kullanılıyor;
rollback çalışıyor; metrik tablosu doluyor.

---

## Faz 5b — En iyi tahminci ve sızıntısız değerlendirme

Faz 5'in açık sorusuna karar (seçenek 3) ve Pi'deki ilk gerçek turun (2026-12-18) bulguları. 27 Aralık 02:00
UTC turundan önce canlıda olmalı. Numaralar kullanıcının talimatındaki gibi (4 yok).

- [x] 5b.1 **Şampiyon sızıntısı:** TKM ile eğitilmiş şampiyon (`metrics.train_to`) backtest penceresinin bir
      kısmını eğitimde görmüştür. Karar yalnız `train_to`'dan sonraki başlangıç saatlerinde; challenger ve
      profil aynı alt kümede karşılaştırılır, rapor tam pencere skorlarını da gösterir. Alt küme
      < `RETRAIN_MIN_DECISION_DAYS` (6; ilk hali sabit 7, PR #15 review'unda ayara çevrildi) → o hafta karar
      yok ("şampiyon sızıntısız değerlendirilemedi"), şampiyon kalır. detector-2025 şampiyonu TKM görmediği
      için tüm pencere. Test: `train_to` pencerenin ortasındaysa yalnız sonrası sayılır; 6.0 gün karar verir,
      5.9 gün vermez.
- [x] 5b.2 **En iyi tahminci:** adaylar {şampiyon, challenger, mevsimsel profil}.
  - Profil sunulabilir model türü: artefakt (yerel saat × haftanın günü) ortalama tablosu + eğitim aralığı;
    aynı `model_registry` ailesinde, lokasyon başına tek aktif satır korunarak (`metrics.kind = "profile"`).
    `model_loader` onu `ITrafficModel` olarak döndürür (lag'leri yok sayar); `prediction_service`
    değişmeden 1–24 sa tahmin üretir.
  - Resmi tatil ve arife günleri Pazar profili (takvim modülü); backtest'teki profil aynı kuralla: ölçülen =
    sunulan.
  - Karar 5b.6'daki kuralla. Yön takası şüphesinde yeni aday (profil dahil) terfi etmez. Profil şampiyonu da
    5b.1 kuralıyla değerlendirilir.
  - B2 yedeği, rollback CLI, günlük metrik tablosu ve Telegram özeti profil türünü de gösterir.
- [x] 5b.3 **Derin geçmiş:** B2'den gün indirmeden önce o günün saat klasörleri listelenir (Class C);
      20'den az saat dosyası olan gün indirilmez, `DEEP_B2_TRIED_TTL` ile işaretlenir, rapora "B2'de eksik
      gün" yazılır (backfill önce 2026-08-11 → 2026-11-13 kayıp penceresine takılıyordu).
- [x] 5b.5 **Parça günler:** günde 20'den az ölçülü saati olan günler (kurtarılmış 3 saatlik günler dahil)
      eğitim örneklerinden, `fit_state`'ten ve profil hesabından tamamen çıkarılır; ölçümlerde kalabilir.
      Test: parça gün eklemek kararı ve skorları değiştirmez.
- [x] 5b.6 Karar kuralı (PR #15 review'unda düzeltildi):
  1. Yeni aday = {challenger, profil} içinde skoru ölçülebilen en düşük olan. İkisi birbirinden
     `RETRAIN_MIN_IMPROVEMENT`'tan daha yakınsa profil seçilir.
  2. Şampiyon ölçülebiliyorsa yeni aday skoru ≤ (1 − `RETRAIN_MIN_IMPROVEMENT`) × şampiyon skoru ise geçer,
     değilse şampiyon kalır. Şampiyon ölçülemiyorsa yeni aday alınır.
  3. Takas şüphesi ve sızıntısız değerlendirme kuralları aynen kalır.

  İlk hali "kazanan profil dahil her adaydan %2 iyi olmalı" idi. Challenger ile profil yakınken kötü şampiyonu
  canlıda bırakıyordu (Pi 2026-12-18, CAGLAYAN_DONUS: profil 8.60, challenger 8.72, şampiyon 11.33).
- [x] 5b.7 `backup_verified_at` doğrulamanın gerçek anını yazar (turun başlangıcını değil).

**Kabul kriterleri:** `tests/unit` + entegrasyon + ruff (F, E9, B) temiz; ops.md, plan ve rapor güncel.

---

## Faz 5c — Profilden sapma modeli (fikir, henüz kod yok)

Kullanıcının 2026-12-18 notu (PR #15 review'u). Veri büyüyünce ele alınacak: Nisan–Temmuz bin deposu eğitim
verisine girdiğinde. Başlamadan önce kullanıcıyla kapsam netleşir.

- [ ] 5c.1 **Hedef:** LightGBM doğrudan hızı değil, profilden sapmayı (hız − mevsimsel profil) öğrenir. Sunulan
      tahmin = profil + tahmin edilen sapma.
- [ ] 5c.2 **Ufka göre davranış:** kısa ufukta güncel sapmayı kullanır (son ölçülen saatlerin profilden farkı);
      uzun ufukta sapma söner, tahmin profile döner.
- [ ] 5c.3 **Değerlendirme:** backtest'te dördüncü aday olarak denenir: {şampiyon, challenger, profil, sapma
      modeli}. Aynı pencere, aynı sızıntısız değerlendirme ve aynı karar kuralı (`decide_best`).

Başlarken netleşecek sorular:
- Profil, sapma modelinin eğitim aralığından hesaplanmalı ki backtest'te hedef saatleri görmesin.
- Sunulan artefakt model ile profil tablosunu birlikte taşır. Bu, registry'de yeni bir `kind` ve
  `model_loader`'da yeni bir dal demektir.
- Uzun ufukta profile dönüş nasıl sağlanacak: model bunu ufuk özelliğiyle kendisi mi öğrenecek, yoksa
  ufka göre açık bir sönüm mü uygulanacak?
- `decide_best`'te yeni aday seçimi nasıl olacak? Örneğin sapma modeli de "profilden %2 iyi değilse profil"
  kuralına tabi olabilir.

---

## Faz 6 — Tüm segmentler için tahmin (hazır modülü canlıya alma)

Patch'teki `src/segment_forecast/` modülü ~12K segmentin her biri için 15 dk – 24 saat ufuklarında
hız + TKM yoğunluk sınıfı (1–4) tahmini üretir. Ufuk başına global LightGBM (direct, recursive
değil), zaman sızıntısı olmayan profil ve özellikler, persistence + profil baseline'larına karşı
backtest raporu. Worker job fonksiyonları `src/services/segment_forecast_worker.py`'de hazır.

- [x] 6.1 **İlk eğitim (gerçek veriyle):** *(Faz 6a: Mac'te, 2026-11-15 → 12-20, 14.246 segment; report.md
      aşağıda "Faz 6a" raporunda; Pi'ye kopyalama kullanıcıda)* RAM ≥ 8 GB bir makinede:
      ```
      python -m src.segment_forecast.cli ingest-b2 --from <arşivin ilk günü> --store /data/segment_bins
      python -m src.segment_forecast.cli export-geometry --out /data/segment_geometry.json
      python -m src.segment_forecast.cli train --store /data/segment_bins --geometry /data/segment_geometry.json --models-dir /data/segfc_models
      ```
      `report.md`'yi Faz Raporu'na **aynen** koy (reviewer gerçek doğruluğu buradan değerlendirecek;
      gerekirse hiperparametre/özellik ayarı istenecek). Bin deposu ve artefaktı Pi'deki
      `traffic_archive` volume'üne kopyala (`/var/lib/traffic-archive/segment_bins`,
      `/var/lib/traffic-archive/segment_forecast/models`).
- [x] 6.2 **Compose:** *(Faz 6a)* worker'a `SEGFC_ARTIFACTS_DIR`, `SEGFC_BINS_DIR`, `SEGFC_GEOMETRY_PATH`
      (hepsi volume altında). API yalnızca Redis okur.
- [x] 6.3 **Job'ları bağla:** *(Faz 6a)* `generate_segment_forecasts` (`{3,18,33,48}`, max_silence 45 dk),
      `evaluate_segment_forecasts` (her saat :52), `export_daily_segment_bins` (00:40 UTC),
      `refresh_segment_profile` (Pazartesi 02:40 UTC), startup'ta `segment_forecast_startup`.
      Model artefaktı yoksa job'lar sessizce atlamalı (bu zaten böyle yazıldı) ama `monitor_system`
      "segment modeli yok" `warning`'i versin.
- [x] 6.4 **API:** *(Faz 6a)* `src/api/v1/routes/segment_forecast.py`, `main.py`'de include:
  - `GET /api/v1/segments/forecast?horizon=60` → Redis `segfc:h:{dk}` (ham JSON geçir; yoksa 404;
    desteklenmeyen ufuk 422).
  - `GET /api/v1/segments/forecast/meta` → `segfc:meta`.
  - `GET /api/v1/segments/forecast/segment/{segment_id}` → `segfc:seg` hash'inden.
  - `GET /api/v1/segments/forecast/metrics?hours=24` → `segment_forecast_metrics`'ten ufuk bazında
    n-ağırlıklı MAE, sınıf doğruluğu, persistence MAE + `meta.backtest`.
- [x] 6.5 **Frontend:** *(Faz 6b; sınıf → renk / etiket tek kaynağı `frontend/src/utils/congestion.js`, sunulan
      tahminci etikette; etiketler ve palet Faz 6b2'de İBB canlı haritasının eşlemesi)* haritaya ufuk seçici (Şimdi · +15 dk · +30 dk · +1 sa · +2 sa · +3 sa · +6 sa ·
      +12 sa · +24 sa). Seçilen ufukta segment renkleri `/segments/forecast?horizon=` sınıfından gelir;
      "Tahmin: HH:MM için · model sürümü · son güncelleme" etiketi; tahmin yoksa canlıya düş.
- [x] 6.6 *(Faz 6c; `src/segment_forecast/trainer.py`, compose `trainer`, `deploy/systemd/`, docs/ops.md "Aylık
      trainer")* **Otomatik aylık yeniden eğitim:** Pi'de worker'ın bellek sınırı tam eğitime yetmez.
      Compose'a `profiles: [train]` ile `trainer` servisi ekle (aynı imaj, `mem_limit` Pi RAM'ine göre
      4–6 GB). Host'ta systemd timer (ayda bir, gece) `docker compose --profile train run --rm trainer`
      çalıştırır. Trainer: bin deposundan (artık her gece `export_daily_segment_bins` ile kendiliğinden
      büyüyor) son 120 günle eğitir; **champion'ı aynı test penceresinde değerlendiren** bir
      `evaluate-artifact` CLI komutu ekle; yeni model daha iyiyse `LATEST`'i günceller, değilse
      bırakır; sonucu Telegram'a gönderir. systemd unit/timer dosyalarını `deploy/systemd/` altına koy
      ve `docs/ops.md`'ye kurulumunu yaz.
      **Pi kısıtları (2026-12-21 kullanıcı notu; kod 6c'de):**
      - Pi'de swap yok; RAM 7,8 GiB (DB sınırı 2 GB, worker 2,5 GB). Trainer `mem_limit` en çok 3 GB.
      - Trainer süreci `oom_score_adj=1000`. Başlamadan önce `MemAvailable` ≥ 3,5 GiB değilse atla + warning.
      - Eğitim örneği sayısı (`sample_pairs` n_max / `--max-train-rows`) 3 GB'a sığacak şekilde. İlk eğitim
        Mac'te varsayılan 1,5 M satırla tepe RSS 3,4 GB ölçtü (14.246 segment, 36 gün; `/usr/bin/time`
        footprint 4,6 GiB). Pi'de daha az satır ve `ARROW_DEFAULT_MEMORY_POOL=system` gerekecek.
      - `evaluate-artifact` şampiyonu yalnız `train_to` sonrası saatlerde ölçsün. Bu aralık 6 günden kısaysa
        karar yok (Faz 5b dersi).
      - Zamanlama Pazar 02:00–04:00 job kümesinden (retrain, tablo yedeği, restore drill) ve Pazartesi 02:40
        `refresh_segment_profile`'dan uzak olsun.
      - Bin deposu Nisan–Temmuz günleri eklenince trainer bunları kendiliğinden kullanır (< 20 saatli günler
        dışarıda).
      **TKM 5. sınıfı (Faz 6b notu):**
      - Hız → sınıf eşikleri booster'dan ayrı, eğitimden sonra oturtulur. 5. sınıf için 4. eşik yeniden eğitim
        gerektirmez: trainer `train --n-classes 5` ile çağırsın (`TrainConfig.n_classes`; artefakt `thr1..thr4`,
        `meta.json` → `classes` [1..5], makro-F1 1–5).
      - Sınıf etiketi kararı verildi (Faz 6b2): 5 = Çok Yoğun, yoğun tanımı ≥ 4 (`evaluate.JAM_MIN_CLASS`).
      - Mevcut artefaktta 4. eşiğin etkisi (Faz 6b raporu): model 15 dk sınıf-5 F1 0 → 0,44, doğruluk
        %81,8 → %82,1; gerçek hızla üst sınır doğruluk %93,2 → %94,2.
      - Şampiyon / challenger karşılaştırması aynı sınıf kümesinde yapılmalı. 4 sınıflı şampiyonla 5 sınıflı
        aday doğruluk ve makro-F1'de doğrudan karşılaştırılamaz; karar MAE'den verilir ya da şampiyonun
        eşikleri aynı pencerede yeniden oturtulur.
- [x] 6.7 *(Faz 6a: `tests/integration/test_segment_forecast_integration.py`)* Patch'teki worker kodu Postgres'e karşı henüz çalıştırılmadı: dev'de her job'u en az bir kez
      çalıştır ve sorunları düzelt (özellikle `_AGG_SQL`, `_LivePanelCache`, Redis pipeline boyutu).

**Kabul kriterleri:** dev/Pi'de her 15 dk Redis anahtarları yenileniyor; `generate_segment_forecasts`
Pi'de < 60 sn ve worker belleği (`docker stats`) < 1.2 GB; API uçları çalışıyor;
`segment_forecast_metrics` saatlik doluyor; frontend ufuk seçici çalışıyor; trainer bir kez elle
tetiklenip champion/challenger kararını vermiş.

---

## Faz 7 — Operasyon sertleştirme

- [x] 7.1 *(Faz 7b: imajlarda sır yok, karar public; workflow'dan PAT login kaldırıldı, paket görünürlüğü ve secret
      silme kullanıcıda)* **GHCR erişimi:** tercih edilen çözüm GHCR paketlerini public yapmak ve Pi'deki
      `docker login`'i kaldırmak (sır süresi derdi biter). Public olmayacaksa
      `SECRET_EXPIRY_GHCR_PAT` env'i ile Faz 1 alarmına bağla. Kararı rapora yaz.
- [x] 7.2 *(Faz 7b: `2.29.1-pg16@sha256:252a…`, `redis:7.4.10-alpine@sha256:e772…`; prosedür ops.md "Sürüm sabitleme
      ve yükseltme")* `timescale/timescaledb:latest-pg16` → Pi'de çalışan sürüme sabitle
      (`SELECT extversion FROM pg_extension WHERE extname='timescaledb'`); yükseltme prosedürünü
      `docs/ops.md`'ye yaz. `redis:7-alpine` de minör sürüme sabitlensin.
- [x] 7.3 *(Faz 6a'da yapıldı: 512mb + volatile-lru + `redis_memory` warning; heartbeat / alarm / kesici
      anahtarları da TTL'li, ayrıntı Faz 6a raporunda. Faz 6b: `evicted_keys` artarsa `redis_eviction` critical,
      `redis_memory` %85'te critical)* Redis `maxmemory-policy allkeys-lru` → `volatile-lru` (ARQ kuyruk anahtarları
      atılmasın); tüm cache anahtarlarının TTL'li olduğunu kontrol et.
- [x] 7.4 *(Faz 7a)* Production açılış kontrolü: `APP_ENV=production` iken `ADMIN_PASSWORD` veya
      `ADMIN_JWT_SECRET` varsayılan değerdeyse `critical` alarm + admin login'i reddet.
- [ ] 7.5 *(deploy kısmı: deploy zaten Tailscale üzerinden (`tailscale/github-action`); Faz 7b'de api/frontend portları
      127.0.0.1'e bağlandı. Yayın yolunun belgelenmesi 7c'de, aşağıdaki nota bak)* **Pi'ye erişim:** PPPoE IP değişince SSH deploy kırılır. Tailscale (GitHub Action'ı var)
      veya Cloudflare Tunnel ile deploy'u sabit adrese taşı; alternatif DDNS. Sitenin yayın yolu
      (reverse proxy / tunnel / SSL yenilemesi) repoda yok — `docs/ops.md`'ye mevcut kurulumu ve
      yenileme mekanizmasını yaz; UptimeRobot SSL süresi takibi (Faz 1.4) bunu izler.
- [x] 7.6 *(migrate'in DB-ileride toleransı Faz 7a'da; SHA etiketi, smoke test, otomatik geri dönüş, workflow_dispatch tag,
      deploy:last + monitor `deploy_rollback` Faz 7b'de. Telegram yerine monitor alarmı (bildirim kanalı açılınca o
      da gider). Kabul tatbikatı Pi'de kullanıcıda: PR #24 açıklaması)* **Deploy güvenliği:** imajları commit SHA ile de etiketle; deploy sonrası smoke test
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
- [x] 7.8 *(PR #13 notu; Faz 7a)* `ARCHIVE_DOWNLOAD_REMOTE` boşsa ya da native `b2` tipinde bir remote'a işaret ediyorsa monitor `warning` versin (tek nesne okuyan yollar — `cat_file`, `copy_file` — BTK engeline düşer).
- [x] 7.9 *(PR #21 notu; Faz 7a)* `tests/unit/test_holiday_calendar.py::test_matches_previous_training_tatil_algorithm` kabuğun yerel dil ayarına bağlı: `LANG=C.UTF-8` altında `holidays` tatil adlarını İngilizce veriyor, test Türkçe adı aradığı için düşüyor (`main`'de de; `LC_ALL=C` ile geçiyor). Üretim kodu `language="tr"` ile çağırdığı için etkilenmiyor. Test yerelden bağımsız hale getirilsin (adı değil tatil türünü / tarihi karşılaştırsın ya da `language="tr"`'yi açıkça versin).

- [x] 7.10 *(Faz 7a)* Worker belleği alarmı: cgroup `memory.current` − `inactive_file` / `memory.max` → %70 warning,
      %85 critical; son 7 günün günlük tepesi Redis'te (TTL'li), Faz 8 raporu için.
- [x] 7.11 *(Faz 7a)* Disk dolma tahmini: `disk_used_pct` + `db_size_bytes` günlük örneği (14 gün, TTL'li); doğrusal
      eğilim 14 günde %90'a ulaşıyorsa warning.
- [x] 7.12 *(Faz 7a)* `predictions` retention 180 gün (migration 0023); saklama süreleri tek tabloda `docs/ops.md`.
- [x] 7.13 *(Faz 7a)* `model.py` "Parça günler" logu tek satır özet (sayı + aralık), ayrıntı DEBUG.
- [x] 7.14 *(Faz 7a)* Dockerfile tabanı `python:3.11-slim-trixie` (Debian 13, pg_dump 17).
- [x] 7.15 *(Faz 7b)* `docker-compose.prod.yml` api `127.0.0.1:8001:8000`, frontend `127.0.0.1:8002:80`: Docker yayınlanan
      portları ufw'yi atlayarak açar, nginx zaten 127.0.0.1'e proxy ediyor.
- [ ] 7.16 *(7c'ye not, kod yok)* 7.7 runbook'unda belgelenecek (2026-12-22'de Pi'den toplanan bilgi):
      - **Yayın yolu:** cloudflared (token-file, yerel config ingress) → nginx yalnız 127.0.0.1:8080/8081 → proxy_pass
        127.0.0.1:8001 (api), 127.0.0.1:8002 (frontend). Aynı nginx 3000 (ai.), 8010 (health.), 9000 (another.)
        projelerini de taşıyor; finance. cloudflared'den doğrudan 8790'a. SSL Cloudflare'de (yenileme mekanizması 7c'de
        doğrulanacak), UptimeRobot SSL takibi (Faz 1.4).
      - **ufw:** açık, yalnız 22/tcp ← 100.94.70.29 (Tailscale). Docker yayınlanan portları ufw'yi atlar (7.15).
      - **Pi'deki diğer projeler:** ai-scrape, project-watchdog aynı RAM'i paylaşıyor; ops.md "Bellek bütçesi (Pi)"
        tablosuna onların sınırları/ölçümleri de girsin.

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

### Faz 3a — Canlı veriyi lokasyon tahminine bağlama (eşlemesi olan 4 lokasyon)
- **Branch / PR:** `faz-3a-canli-veri` (`main` @ `cec1cf6`'dan) ·
  https://github.com/oguzhangkckc/python-traffic-prediction/pull/8
- **Kapsam:** 3.1, 3.2'nin migration kısmı, 3.4–3.8 ve reviewer'ın ön notlarından 1–5. Kalan 8
  lokasyonun eşlemesi (aday tablosu → onay → migration) ve 3.3 Faz 3b'de.
- **Yapılanlar:**
  - **Plan 2.1 metni düzeltildi** (Faz 2 kararı): `is_holiday` = resmi tatil ∪ Ramazan/Kurban
    arifesi; 28 Ekim yalnız `is_half_day`.
  - **3.1 15 dk özet bağlandı.** `aggregate_segment_bins` `JOB_REGISTRY`'de: dakika
    {1, 16, 31, 46}, `max_silence` 30 dk. Değişiklikler `src/services/segment_forecast_worker.py`'de:
    - Hata artık yutulmuyor: job `False` döner ve heartbeat hatayı görür. Eskiden `0` dönüp
      başarı sayılıyordu.
    - Yeni `aggregate_segment_bins_catchup(max_hours=24)`: tablodaki son bin'den (bir bin geri)
      başlayıp saat saat özetler. Tablo boşsa son 24 saati özetler.
    - Kullanılmayan `segment_forecast_startup` silindi. Catch-up artık açılış job'unda (not 1).
  - **3.2 (3a kısmı) Eşleme DB'de.**
    - Migration `0017_add_location_segment_mapping`: `traffic_locations`'a `segment_ids INTEGER[]`,
      `segment_bearing REAL` ve `mapping_updated_at TIMESTAMPTZ` eklendi. Mevcut 4 eşleme yazıldı:
      FSM_AVRUPA 472, FSM_AVRUPA_DONUS 10472, D100_15TEMMUZ_AVRUPA 10444,
      D100_15TEMMUZ_AVRUPA_DONUS 444. Yazım `WHERE segment_ids IS NULL` guard'lı; yeniden koşunca
      sonradan değişmiş eşlemeye dokunmaz.
    - `segment_bearing`, `segment_geometry`'deki ilk → son koordinattan pusula açısı olarak hesaplanır
      (`location_alignment.bearing_statement()`). Geometri migration'dan sonra gelirse worker'ın
      lokasyon hizalama adımı aynı UPDATE'i tekrar koşar.
    - `LOCATION_SEGMENT_MAP` silindi; artık kodda sabit eşleme yok.
      - `/locations` ve `/locations/{code}`: frontend'in kullandığı `segment_id` alanı aynı kaldı
        (ilk segment), yanına `segment_ids` eklendi.
      - `/comparison`: `WHERE segment_id = ANY(:sids)` ile okur.
    - ORM (`LocationDB`) ve entity (`TrafficLocation`) alanları eklendi.
  - **3.4 Saatlik lokasyon ölçümü.** Mantık `src/services/location_measurements.py`'de, job
    `src/services/location_worker.py`'de: `materialize_location_measurements`, her saat :05.
    - Hesap: her 15 dk bin'de lokasyon segmentlerinin hız medyanlarının ortalaması alınır, sonra
      saatin bin'lerinin ortalaması. Saatte 2'den az geçerli bin varsa o saat yazılmaz.
    - Yazılan satır: `time` = saat başı UTC, `source='tkm_segment'`, `vehicle_count` NULL,
      `density_index` = 1 − hız/120 (0..1'e kırpılır). `direction` mevcut etiketler
      (`location_direction()`, testte seed kayıtlarıyla aynı).
    - Upsert `ON CONFLICT (time, location_id) … WHERE source = EXCLUDED.source`: `csv_seed`
      satırlarının üzerine yazılmaz.
    - Açılışta son 48 saat catch-up yapılır.
  - **3.5 + reviewer notu 3: kendini tamamlayan backfill.** `backfill_location_measurements`
    job'u, her saat :25, timeout 30 dk.
    - Son 8 günde eksik lokasyon-saatlerini bulur. Günleri yeniden eskiye doğru, sırayla
      `segment_traffic_15m` → bin deposu (`SEGFC_BINS_DIR`) → B2 ham arşivinden doldurur
      (`ingest_from_b2`, gün başına). 15m'den yalnız eksik pencere okunur.
    - B2'den çalıştırma başına en fazla 1 gün çekilir; gün bittikten 2 saat sonra denenir.
    - Redis `backfill:b2_tried:<gün>` işareti:
      - indirme başlarken `in_progress`, 6 sa;
      - başarıda istatistik JSON'u, 10 gün;
      - hatada `error:<Tür>`, 6 sa sonra yeniden dener.
    - Pi koruması:
      - `aggregate_files`'a `memory_limit` ve `spill_dir` parametreleri geldi (DuckDB
        `SET memory_limit`, `SET temp_directory`). Job `SEGFC_DUCKDB_MEMORY_LIMIT=512MB` ve
        `SEGFC_DUCKDB_THREADS=2` geçer.
      - Geçici klasör `SEGFC_TMP_DIR/segfc_ingest` volume altında. İş bitince, hata olsa da,
        thread'in içinde silinir.
    - CLI kaldı: `python -m src.scripts.backfill_location_measurements --from … [--to …] [--b2-days N]`.
      Aynı `backfill_missing` fonksiyonunu kullanır, idempotent; B2 varsayılan kapalı.
  - **`export_daily_segment_bins` bağlandı** (00:40 UTC, `max_silence` günlük). Depoda olmayan son
    günlerin 15 dk özetlerini parquet'e yazar; backfill'in 2. kaynağı ve Faz 5'in eğitim verisi.
  - **Reviewer notu 1: açılış bloklanmıyor.** `_unified_startup` yalnız
    `ctx["redis"].enqueue_job("location_startup_catchup")` yapar; enqueue hatası loglanıp yutulur.
    Job şunları yapar: 15 dk özet catch-up'ı, ardından 48 saatlik materialize. Logda
    `Açılış catch-up bitti: {bins, bins_seconds, measurements, seconds}` satırı çıkar.
    `functions`'a eklendi, cron değil; `JOB_REGISTRY` adları değişmedi.
  - **3.6 `PredictionService`** (`src/services/prediction_service.py`):
    - Tahminleri lag olarak kullanan dal (`get_predictions_for_time_range`) ve "son ölçümü
      kopyala" fallback'i silindi. Lag kaynağı yalnız `traffic_measurements`.
    - Özyineleme son gerçek ölçümün bir sonraki saatinden başlar. Aradaki saatler (≤ 3 sa) ara adım
      olarak tahmin edilip lag'e beslenir. Logda
      `"<kod>: gerçek ölçüm kullanıldı — N saat, son <zaman>"` çıkar.
    - `PREDICTION_MAX_DATA_AGE_HOURS` (varsayılan 3) aşıldıysa ya da hiç ölçüm yoksa tahmin yine
      üretilir: özyineleme şimdiki saatten başlar, eksik lag'ler `seasonal_mean`'e düşer,
      `confidence=0.3`, `Prediction.degraded=True`. API yanıtında `degraded: true` görünür (cache
      üzerinden; API cache'te yoksa tahmini yeniden üretir, DB'den okumaz).
    - Hedef saatler saat başına yuvarlandı. Yan etkisi: Open-Meteo saatlik hava tahmini artık
      eşleşiyor (aşağıda "Davranış değişiklikleri").
    - `fill_gap.py` başına deprecation notu eklendi (silinmedi).
  - **Reviewer notu 4: tek degraded alarmı.** `check_predictions_degraded()`
    (`monitor_checks.py`) etkilenen lokasyonları tek bir `predictions_degraded` warning'inde
    listeler. Örnek mesaj: `2 lokasyonda son gerçek ölçüm 3 saatten eski: A (hiç ölçüm yok),
    B (3.0 sa)`. `monitor_system` her turda son 8 günün lokasyon başı son ölçümünü okur.
    `monitor:status`'a (`/health`) `location_data_age_hours` ve `unmapped_locations` eklendi.
  - **3.7 Saat dilimi.** `feature_engineer.local_time()` aware zamanı Istanbul'a çevirir, naive
    zamanı yerel kabul eder. Bu yerel saat şuralarda kullanılıyor:
    - `prepare_dataframe` (index);
    - `make_prediction_row`;
    - `seasonal_mean` fallback anahtarı.
  - **3.8 Kaynak farkı.** Aşağıda 24 saatlik tablo var. 7 günlük sürüm için salt okunur
    `python -m src.scripts.source_diff_report --days 7` eklendi (Pi'de bir hafta sonra koşulacak).
  - **Ek (3.7'nin "seed'i kontrol et" maddesi):** `seed_data.parse_csv` CSV saatlerini açıkça
    `Europe/Istanbul` olarak işaretliyor. Neden: aşağıdaki asyncpg bulgusu.
  - Dokunulan dosyalardaki ruff F/B borcu da temizlendi: route'larda B008, B904, F841;
    `segment_forecast_worker`'da ve bir test yardımcısında B905.
- **Plandan sapmalar ve nedenleri:**
  1. **Eşleme cache'i yok (3.2'de "process içi cache, 10 dk").** `/locations` ve `/comparison` zaten
     lokasyon satırını DB'den okuyor; eşleme o satırın kolonu. Ayrı cache ek sorgu kazandırmazdı,
     yalnız 10 dk bayat veri riski getirirdi.
  2. **Açılış özet catch-up'ı 6 değil, son bin'den itibaren en fazla 24 saat.** `segment_traffic`
     arşivlenmeden 24 saat tutuluyor. Worker 6 saatten uzun kapalı kalırsa aradaki saatler özetsiz
     kalırdı. İş kuyrukta koştuğu için süre açılışı etkilemiyor.
  3. **`generate_predictions` :00 → :07.** :05'te yazılan bir önceki saat lag olarak görülsün diye.
     :00'da en yeni gerçek saat 1–2 saat eski kalırdı. Yan kazanç: :05'teki takvim istisnası
     yenilemesi de artık tahminden önce koşuyor (Faz 2 risk 3 kapandı). Job adı aynı.
  4. **Materialize son 1 değil 2 tam saati yazar.** Bir önceki saatin geç gelen son bin'i (:01'deki
     özet gecikirse) bir sonraki turda düzeltilir. Upsert olduğu için maliyeti yok.
  5. **Backfill kaynak sırası 15m → bin deposu → B2** (planda "depo, yoksa 15m"). Reviewer notu 3'teki
     sıra uygulandı.
  6. **`predictions_degraded` yalnız eşlemesi olan lokasyonlar için.** Eşlemesiz 8 lokasyon 3b'ye
     kadar her saat degraded üretilecek. Onlar için alarm sürekli açık kalıp asıl sorunu gizlerdi.
     Bu yüzden `/health`'te `unmapped_locations` altında listeleniyorlar. 3b'den sonra liste boşalır
     ve hepsi alarm kapsamına girer.
  7. **3.8 tablosu 7 değil 24 saatlik.** Dev'de TKM saatlik geçmişi yok; prod DB'ye bağlanmamak için
     (not 6'nın ilkesi) sitenin herkese açık `/comparison` ucundan (son 24 sa, 4 eşlemeli lokasyon)
     üretildi. 7 günlük tablo için script eklendi (tek seferlik işler 3).
- **Davranış değişiklikleri ve bulgular (reviewer'ın bilmesi gerekenler):**
  1. **Canlı tahminler artık 3 saat kaymış saat özelliğiyle üretilmiyor** (3.7, kanıt aşağıda).
     Sitedeki tahmin eğrileri belirgin değişecek: sabah zirvesi ~3 saat erkene kayıyor.
  2. **Hava durumu canlı tahmine ilk kez giriyor.** Eskiden hedef zaman `now + adım` (dakikalı)
     olduğu için saatlik Open-Meteo kayıtlarıyla hiç eşleşmiyordu; `RAIN_MM` ve `SNOWFALL_CM` hep 0'dı.
     Artık hedefler saat başı ve eşleşiyor (`test_hourly_weather_forecast_is_matched`). Yağışlı
     saatlerde tahminler düşecek.
  3. **asyncpg + naive datetime tuzağı.** asyncpg naive datetime'ı timestamptz'ye **process'in yerel
     saat dilimiyle** çeviriyor. Mac'te (TZ +03) seed doğru yazılıyor (naive 08:00 → 05:00Z).
     Container'da (`TZ` tanımsız = UTC) aynı satır 08:00Z oluyor, yani 3 saat kayık. Prod'daki 2025
     `csv_seed` satırları seed'in nerede koşulduğuna göre kayık olabilir. *(Faz 3b başı: prod'da
     `traffic_measurements` boş; sorun prod'da yok.)*
     - Canlı tahmini etkilemez: son 168 saatte 2025 satırı yok.
     - Faz 5 eğitimi DB'den okursa etkiler. Kontrol sorgusu tek seferlik işler 1'de.
     - `seed_data` artık TZ'den bağımsız; test `TZ=UTC` altında da geçiyor.
  4. **15 Temmuz yön etiketi ile geometri çelişiyor, veri mevcut eşlemeyi destekliyor.**
     - Geometriden hesaplanan açılar:
       - FSM_AVRUPA 472 → 86.5°, FSM_AVRUPA_DONUS 10472 → 266.6° (tutarlı, doğu/batı);
       - D100_15TEMMUZ_AVRUPA 10444 → **321.9° (KB)**. `avrupa_to_anadolu` etiketiyle çelişiyor;
       - D100_15TEMMUZ_AVRUPA_DONUS 444 → 142.1°.
     - Buna karşın canlı hız ters eşleme hipotezini reddediyor. Segment 10444'ü DONUS modeliyle
       karşılaştırınca MAE 25.7; mevcut eşlemeyle 13.4. Segment 444'ü AVRUPA modeliyle
       karşılaştırınca MAE 13.4; mevcut eşlemeyle 8.2.
     - Yani muhtemelen geometrinin nokta sırası (ya da TKM'nin yön tanımı) yanıltıcı. Eşleme
       değiştirilmedi.
     - **3b/3.3 için sonuç:** yeniden eşleme, saklı `segment_bearing`'i referans alacak (±45°).
       Pusula yönünden "doğru" yönü çıkarmaya çalışmayacak.
  5. **TKM ile dedektör arasında seviye farkı var.** TKM gece hızları eğitim verisinden
     sistematik olarak düşük (aşağıdaki tablo). Lag'ler artık TKM'den geldiği için modeller bir
     miktar kötümser tahmin edecek. Asıl çözüm Faz 5.
- **Yeni env değişkenleri** (`.env.example`'da "Faz 3" bölümü, sır yok):
  `PREDICTION_MAX_DATA_AGE_HOURS=3`, `SEGFC_TMP_DIR=/var/lib/traffic-archive/tmp`,
  `SEGFC_DUCKDB_MEMORY_LIMIT=512MB`, `SEGFC_DUCKDB_THREADS=2`. Faz 0 bölümündeki "hiçbir job
  kullanmaz" notu güncellendi.
- **Migration'lar:** `0017_add_location_segment_mapping` (idempotent). Kanıt aşağıda.
- **Test çıktısı:**
  ```
  $ pytest tests/unit -q
  197 passed, 1 warning in 6.33s            (Faz 2 sonu: 161)
  $ TZ=UTC pytest tests/unit -q
  197 passed, 1 warning in 5.19s
  $ REDIS_PORT=6380 REDIS_PASSWORD= pytest tests/integration -m integration -q
  tests/integration/test_calendar_integration.py ....
  tests/integration/test_location_measurements_integration.py .....
  tests/integration/test_monitor_integration.py ..
  11 passed in 2.52s
  $ { git diff --name-only; git ls-files --others --exclude-standard; } | grep '\.py$' | xargs ruff check --select F,E9,B
  All checks passed!                        (değişen/yeni 31 .py dosyası)
  ```
  Yeni testler:
  - `tests/unit/test_location_measurements.py`
  - `tests/unit/test_location_worker.py`
  - `tests/unit/test_prediction_service.py`
  - `tests/unit/test_feature_engineer_tz.py`
  - `test_location_jobs_schedule`, `test_predictions_degraded_lists_only_stale_locations`
  - monitor_worker'da degraded ve eşlemesiz lokasyon testleri
  - `test_aggregate_files_with_pi_limits_matches_default`
  - `tests/integration/test_location_measurements_integration.py` (5; dev DB'de savepoint +
    rollback, iz bırakmaz)
- **Kabul kriterleri kanıtı:**
  1. *Eşlemeli lokasyonlar için saatlik `traffic_measurements` satırları* (dev, worker canlı):
     ```
     $ psql -c "select l.code, m.time, m.average_speed, m.density_index, m.direction, m.vehicle_count, m.source …"
     D100_15TEMMUZ_AVRUPA      |2026-12-16 09:00:00+00|36.5|0.6958|avrupa_to_anadolu|NULL|tkm_segment
     D100_15TEMMUZ_AVRUPA_DONUS|2026-12-16 09:00:00+00|65.0|0.4583|anadolu_to_avrupa|NULL|tkm_segment
     FSM_AVRUPA                |2026-12-16 09:00:00+00|77.0|0.3583|avrupa_to_anadolu|NULL|tkm_segment
     FSM_AVRUPA_DONUS          |2026-12-16 09:00:00+00|64.5|0.4625|anadolu_to_avrupa|NULL|tkm_segment
     D100_15TEMMUZ_AVRUPA      |2026-12-16 11:00:00+00|39.7|0.6694|avrupa_to_anadolu|NULL|tkm_segment
     D100_15TEMMUZ_AVRUPA_DONUS|2026-12-16 11:00:00+00|66.0|0.45  |anadolu_to_avrupa|NULL|tkm_segment
     FSM_AVRUPA                |2026-12-16 11:00:00+00|65.8|0.4514|avrupa_to_anadolu|NULL|tkm_segment
     FSM_AVRUPA_DONUS          |2026-12-16 11:00:00+00|60.3|0.4972|anadolu_to_avrupa|NULL|tkm_segment
     ```
     09:00 satırları açılış catch-up'ından, 11:00 satırları 12:05Z'deki zamanlanmış materialize'dan
     geliyor. Dev collector bugün yalnız 09:20–09:52Z ve 11:25Z'den sonra çalıştı. 10:00 saatinde
     bin olmadığı için yazılmadı; beklenen davranış.
     12 lokasyonun hepsi 3b'deki eşleme onayından sonra gelecek.
  2. *Tahmin logunda "gerçek ölçüm kullanıldı"* (dev worker, zamanlanmış cron'lar: :02 monitor →
     :05 materialize → :07 tahmin; elle tetikleme yok):
     ```
     # saatler worker logunda yerel (15:0x İstanbul = 12:0x UTC); ufuk listesi yereldeki .env'den (1–24)
     15:02:00 WARNING ALARM [warning] predictions_degraded: Tahminler gerçek ölçüm olmadan üretiliyor — 4 lokasyonda son gerçek ölçüm 3 saatten eski: D100_15TEMMUZ_AVRUPA (3.0 sa), D100_15TEMMUZ_AVRUPA_DONUS (3.0 sa), FSM_AVRUPA (3.0 sa), FSM_AVRUPA_DONUS (3.0 sa). …
     15:05:00 INFO materialize_location_measurements: 2026-12-16T10:00:00+00:00 → 2026-12-16T12:00:00+00:00, 4 satır
     15:07:02 INFO ALARM düzeldi predictions_degraded: Tahminler gerçek ölçüm olmadan üretiliyor (5 dk)
     15:07:03 INFO 24 tahmin uretildi: CAGLAYAN (horizons=[1, …, 24], degraded=True)      # eşlemesiz 8 lokasyon aynı
     15:07:08 INFO FSM_AVRUPA: gerçek ölçüm kullanıldı — 2 saat, son 2026-12-16T11:00:00+00:00
     15:07:09 INFO 24 tahmin uretildi: FSM_AVRUPA (horizons=[1, …, 24], degraded=False)
     15:07:09 INFO FSM_AVRUPA_DONUS: gerçek ölçüm kullanıldı — 2 saat, son 2026-12-16T11:00:00+00:00
     15:07:10 INFO D100_15TEMMUZ_AVRUPA: gerçek ölçüm kullanıldı — 2 saat, son 2026-12-16T11:00:00+00:00
     15:07:10 INFO D100_15TEMMUZ_AVRUPA_DONUS: gerçek ölçüm kullanıldı — 2 saat, son 2026-12-16T11:00:00+00:00
     15:07:11 INFO  10.92s ← cron:generate_predictions ● True
     ```
  3. *`grep` lag amaçlı kullanım göstermiyor:*
     ```
     $ grep -n "get_predictions_for_time_range" src/services/prediction_service.py
     (çıktı yok, exit 1)
     ```
     Kilit testi `test_empty_measurements_never_reads_predictions_and_is_degraded`:
     `traffic_measurements` boşken `get_predictions_for_time_range` AssertionError fırlatan bir
     sahteyle değiştirilmiş durumda. Tahmin `degraded=True` ve `confidence=0.3` ile üretiliyor.
  4. */comparison DB eşlemesiyle çalışıyor:* `test_api_reads_mapping_from_db`
     - dev DB'de FSM_AVRUPA eşlemesi geçici olarak değiştirilir;
     - `/locations/FSM_AVRUPA` `segment_ids`'i DB'den döner;
     - `/comparison` yeni eşlemenin segment verisini kullanır;
     - rollback ile `{472}`'ye geri döner.
  5. *Eşleme kaybı simülasyonu* → 3b (3.3).
  6. *Reviewer notu 1, açılış süreleri* (dev worker, gerçek `UnifiedWorkerSettings`):
     ```
     # 1. tur (yereldeki .env: toplama 1 dk), 11:24:58Z başlatıldı
     14:24:59 INFO Starting worker for 33 functions: …
     14:25:00 INFO Açılış catch-up kuyruğa atıldı
     14:25:00 INFO Worker açılışı 0.6s sürdü; cron'lar başlıyor
     14:25:00 INFO aggregate_segment_bins_catchup: 2026-12-15T11:15:00+00:00 → 2026-12-16T11:15:00+00:00, 26122 satır
     14:25:00 INFO Açılış catch-up bitti: {'bins': 26122, 'bins_seconds': 0.4, 'measurements': 4, 'seconds': 0.6}
     14:26:00 INFO   1.00s → cron:collect_segment_traffic()
     14:26:02 INFO collect_segment_traffic: 12955 kayıt kaydedildi (toplam segment: 12955)
     # 2. tur (TKM_SEGMENT_COLLECT_INTERVAL_MINUTES=5, prod gibi), 11:30:46Z başlatıldı
     14:30:47 INFO Açılış catch-up kuyruğa atıldı
     14:30:47 INFO Worker açılışı 0.4s sürdü; cron'lar başlıyor
     14:30:48 INFO Açılış catch-up bitti: {'bins': 26055, 'bins_seconds': 0.4, 'measurements': 4, 'seconds': 0.5}
     14:35:00 INFO   1.00s → cron:collect_segment_traffic()
     ```
     - Açılıştan ilk `collect_segment_traffic`'e geçen süre yalnız cron hizalaması: 1 dk aralıkta
       61 sn, prod'daki 5 dk aralıkta 4 dk 13 sn (11:30:47 → 11:35:00). Catch-up bunu etkilemiyor;
       iki turda da catch-up ilk toplamadan önce bitmişti.
     - Prod tahmini: dev'deki 24 saatlik pencerede ~0.1 M ham satır 0.4 sn sürdü. Prod'da 24 saat
       ≈ 12.955 × 288 ≈ 3.7 M satır; doğrusal ölçekle Mac'te ~15 sn, Pi'de birkaç kat. Bu süre
       kuyruktaki job'da geçer (`job_timeout` 900 sn), cron'ları bekletmez.
  7. *Reviewer notu 2, DuckDB = Postgres*: `test_duckdb_and_postgres_aggregation_are_identical`.
     Aynı ham satırlar parquet'e (DuckDB `aggregate_files`) ve `segment_traffic`'e (Postgres
     `_AGG_SQL`) yazıldı; iki taraftaki bin'ler satır satır eşit:
     - çift sayıda gözlemde medyan: 25, n_obs 4;
     - bin sınırı: 10:14:59 bir önceki bin'e, 10:15:00 sonrakine düşüyor;
     - hız filtresi: 0 ve 181 dışarıda, 1 ve 180 içeride → medyan 90.5, n_obs 2;
     - congestion_class tamamen NULL → NULL; kısmen NULL → NULL olmayanlardan hesaplanıyor.
  8. *Reviewer notu 3*: dev'de job'u kuyruktan bir kez koşturdum (B2 kapalı); doldurma yolları
     testlerde.
     ```
     backfill_location_measurements: eksik 764 → 764 (15m 0, depo 0, B2 0; B2 günü -), 0.0s
     ```
     - 764 = 4 lokasyon × 8 gün × 24 saat − yazılı 4 saat. Dev'de doldurulacak kaynak yok;
       doldurma yolları şu testlerde:
       - `test_backfill_uses_sources_in_order_and_one_b2_day_per_run`
       - `test_backfill_fills_from_15m_and_bin_store` (entegrasyon; ikinci çalıştırma hiçbir şey
         doldurmuyor)
       - `test_cancelled_fetch_keeps_day_marked_and_thread_cleans_tmp`
     - `export_daily_segment_bins` belleği: dev DB'ye sentetik tam bir gün yüklendi (12.955
       segment × 96 bin = 1.243.680 satır). Export 2.4 sn sürdü, tepe RSS 451 MB (yalnız
       import'lar 108 MB), parquet 7.6 MB. Sentetik satırlar sonra silindi.
  9. *Reviewer notu 4*: `test_stale_locations_raise_one_degraded_warning`.
     - 3 eşlemeli lokasyondan 2'si eskiyince (biri 5 sa, biri hiç ölçüm yok) tek mesaj gidiyor:
       `FSM_AVRUPA (5.0 sa)` ve `FSM_AVRUPA_DONUS (hiç ölçüm yok)` aynı mesajda. Taze lokasyon ve
       eşlemesiz lokasyon mesajda yok. Veri tazelenince "✅ Düzeldi" geliyor.
     - `test_unmapped_location_is_listed_but_does_not_alarm`: eşlemesiz lokasyon
       `unmapped_locations`'ta, alarm yok.
     - Canlı (dev worker): dev collector 10:00–11:25Z arası kapalıydı. 12:02Z'de son ölçüm (09:00)
       3 saati aştı ve 4 lokasyon için tek alarm açıldı. 12:05'teki materialize 11:00 saatini yazdı,
       12:07'de alarm kapandı. Log kriter 2'de.
     - Dev `monitor:status`:
       ```
       location_data_age_hours: {D100_15TEMMUZ_AVRUPA: 2.45, D100_15TEMMUZ_AVRUPA_DONUS: 2.45,
                                 FSM_AVRUPA: 2.45, FSM_AVRUPA_DONUS: 2.45}
       unmapped_locations: [CAGLAYAN, CAGLAYAN_DONUS, D100_KARTAL, D100_KARTAL_DONUS,
                            D100_KOZYATAGI, D100_KOZYATAGI_DONUS, KUMKAPI, KUMKAPI_DONUS]
       ```
  10. *Reviewer notu 5, 3.7'nin etkisi.*
      - **Yöntem:**
        - aynı model ve aynı geçmiş; eski (`main`) ve yeni feature engineer;
        - prod'daki gibi UTC tz'li hedef zamanlar;
        - now = 2026-12-17 00:00 İstanbul (Perşembe);
        - geçmiş = lokasyon CSV'sinin 2025-11-13..20 haftası, 392 gün (56 hafta) ileri kaydırılmış;
        - "gerçek" = modelin eğitim verisindeki aynı gün/saat (2025-11-20).
      - Örneklem içi olduğu için mutlak hata değil, kaymanın yönü önemli.

      FSM_AVRUPA_DONUS, 24 saatlik tahmin (km/s):

      | Hedef (İst.) | Önce | Sonra | Gerçek |
      |---|---|---|---|
      | 01:00 | 99.0 | 113.2 | 113.0 |
      | 02:00 | 104.7 | 114.0 | 114.0 |
      | 03:00 | 109.6 | 113.3 | 113.0 |
      | 04:00 | 113.7 | 112.6 | 112.0 |
      | 05:00 | 114.0 | 110.0 | 109.0 |
      | 06:00 | 113.6 | **91.4** | **88.0** |
      | 07:00 | 112.4 | **82.6** | **83.0** |
      | 08:00 | 107.6 | 85.8 | 85.0 |
      | 09:00 | **90.0** | 86.3 | 87.0 |
      | 10:00 | **83.4** | 87.8 | 85.0 |
      | 11:00 | 86.3 | 86.9 | 83.0 |
      | 12:00 | 86.1 | 87.0 | 82.0 |
      | 13:00 | 86.2 | 86.5 | 82.0 |
      | 14:00 | 86.2 | 89.0 | 81.0 |
      | 15:00 | 87.8 | 92.6 | 82.0 |
      | 16:00 | 90.6 | 93.0 | 81.0 |
      | 17:00 | 90.1 | 84.2 | 55.0 |
      | 18:00 | 90.5 | 84.5 | 36.0 |
      | 19:00 | 90.8 | 95.9 | 41.0 |
      | 20:00 | 85.0 | 98.0 | 89.0 |
      | 21:00 | 88.9 | 96.8 | 101.0 |
      | 22:00 | 97.8 | 98.5 | 103.0 |
      | 23:00 | 102.1 | 102.8 | 106.0 |
      | 00:00 | 98.5 | 107.5 | 110.0 |

      Sabah düşüşü gerçekte 06:00–07:00'de. Eski kodla 09:00–10:00'a, yani tam 3 saat geç
      düşüyordu; yeni kod gerçekle aynı saatte. Akşam düşüşünü (17–19) ikisi de kaçırıyor: o saat
      özyinelemenin 17.–19. adımı, lag'ler modelin kendi tahminleri.

      12 lokasyonda 24 saatlik MAE (önce → sonra), hepsi iyileşiyor:

      | Lokasyon | Önce | Sonra | Sabah en yavaş saat (önce / sonra / gerçek) |
      |---|---|---|---|
      | FSM_AVRUPA | 13.43 | 7.06 | 11 / 11 / 11 |
      | FSM_AVRUPA_DONUS | 13.48 | 8.76 | 10 / 07 / 07 |
      | D100_15TEMMUZ_AVRUPA | 8.86 | 4.16 | 11 / 11 / 11 |
      | D100_15TEMMUZ_AVRUPA_DONUS | 17.18 | 10.93 | 10 / 08 / 08 |
      | D100_KARTAL | 10.06 | 9.67 | 11 / 11 / 11 |
      | D100_KARTAL_DONUS | 6.79 | 2.37 | 09 / 07 / 10 |
      | D100_KOZYATAGI | 17.72 | 3.52 | 11 / 11 / 09 |
      | D100_KOZYATAGI_DONUS | 7.77 | 1.66 | 11 / 09 / 08 |
      | KUMKAPI | 2.57 | 1.67 | 11 / 11 / 11 |
      | KUMKAPI_DONUS | 2.36 | 1.90 | 08 / 11 / 07 |
      | CAGLAYAN | 7.94 | 4.09 | 11 / 08 / 08 |
      | CAGLAYAN_DONUS | 13.75 | 3.37 | 11 / 11 / 11 |

      *(Sabah penceresi 06–11; 11 = pencerenin sonu, yani o lokasyonda pencere içinde belirgin bir
      sabah çukuru yok.)*

      **Faz 2'deki 2027-01-01 karşılaştırması, 3.7 sonrası yeniden koşuldu.** Yöntem Faz 2'dekiyle
      aynı: TATİL=0 (Faz 2 öncesi prod) ile yeni `is_holiday` karşılaştırılıyor. Fark, iki tarafın
      da yeni (yerel saatli) feature engineer'la koşması. FSM_AVRUPA ufukları:

      | Ufuk | Hedef (İst.) | TATİL=0 | Yeni takvim | Fark | (Faz 2'de fark) |
      |---|---|---|---|---|---|
      | 1h | 01-01 01:00 | 103.52 | 101.96 | −1.56 | +0.15 |
      | 2h | 01-01 02:00 | 107.79 | 105.81 | −1.98 | −0.25 |
      | 3h | 01-01 03:00 | 107.69 | 105.24 | −2.45 | −2.03 |
      | 6h | 01-01 06:00 | 97.82 | 97.64 | −0.18 | −2.86 |
      | 12h | 01-01 12:00 | 54.94 | 54.20 | −0.74 | −17.35 |
      | 24h | 01-02 00:00 | 90.97 | 92.77 | +1.80 | +16.45 |

      Lokasyon başı ortalama |fark| (Faz 2 → şimdi):

      | Lokasyon | Faz 2 | Şimdi |
      |---|---|---|
      | FSM_AVRUPA | 9.36 | 9.25 |
      | FSM_AVRUPA_DONUS | 4.25 | 3.15 |
      | CAGLAYAN | 2.47 | 1.88 |
      | CAGLAYAN_DONUS | 4.77 | 2.15 |
      | D100_15TEMMUZ_AVRUPA | 1.94 | 1.57 |
      | D100_15TEMMUZ_AVRUPA_DONUS | 1.59 | 2.31 |
      | D100_KARTAL | 3.79 | 4.06 |
      | D100_KARTAL_DONUS | 4.46 | 4.63 |
      | D100_KOZYATAGI | 3.09 | 2.58 |
      | D100_KOZYATAGI_DONUS | 2.02 | 2.78 |
      | KUMKAPI | 4.60 | 1.57 |
      | KUMKAPI_DONUS | 0.83 | 0.81 |

      Faz 2'deki 12h −17 / 24h +16'lık büyük farklar, tatil etkisinin yanlış (UTC) saate
      uygulanmasından geliyordu. Yerel saatle FSM_AVRUPA'da ufuk farkları ±2.5 km/s içinde kalıyor.
  11. *3.8 kaynak farkı (24 saat):*
      - Kaynak: prod'un herkese açık `/api/v1/predictions/{kod}/comparison` ucu.
      - Pencere: 2026-12-15 12:00Z – 2026-12-16 11:00Z.
      - TKM hızı = 120 × (1 − yoğunluk); saatin ±15 dk'sı.
      - Seasonal = modelin `seasonal_mean`'i (yerel saat × gün).

      | Lokasyon (segment) | TKM ort | Seasonal ort | Ort fark | MAE | Korelasyon |
      |---|---|---|---|---|---|
      | FSM_AVRUPA (472) | 70.5 | 74.3 | −3.8 | 11.7 | 0.85 |
      | FSM_AVRUPA_DONUS (10472) | 73.6 | 92.1 | **−18.5** | 18.5 | 0.86 |
      | D100_15TEMMUZ_AVRUPA (10444) | 46.9 | 59.9 | **−13.0** | 13.4 | 0.86 |
      | D100_15TEMMUZ_AVRUPA_DONUS (444) | 68.3 | 72.6 | −4.4 | 8.2 | 0.71 |

      - Profil şekli tutarlı (korelasyon 0.71–0.86), ama TKM özellikle gece 15–20 km/s düşük.
        Örnek: FSM_AVRUPA 02:00'de TKM 86 / seasonal 106.
      - 7 günlük tablo: `python -m src.scripts.source_diff_report --days 7` (Pi'de, bir hafta sonra).
        Dev'deki örnek çıktı (1 saatlik veri):
        ```
        Son 1 gün — TKM saatlik ortalama vs model seasonal_mean (km/s; fark = TKM − seasonal)
        lokasyon                          segment  saat  TKM ort  seasonal  ort fark    MAE  korel.
        D100_15TEMMUZ_AVRUPA                10444     2     38.1      42.0      -3.9    3.9     nan
        D100_15TEMMUZ_AVRUPA_DONUS            444     2     65.5      71.3      -5.8    5.8     nan
        FSM_AVRUPA                            472     2     71.4      60.3     +11.1   11.1     nan
        FSM_AVRUPA_DONUS                    10472     2     62.4      83.3     -20.9   20.9     nan
        ```
  12. *Migration 0017 (dev):* `stamp 0016` + `python -m src.scripts.migrate`:
      ```
      INFO  [alembic.runtime.migration] Running upgrade 0016 -> 0017, Add segment mapping columns to traffic_locations
      INFO  [__main__] Şema güncel.
      ```
      - Yeniden koşmadan önce ve sonra `traffic_locations` birebir aynı: eşleme, açı ve
        `mapping_updated_at` değişmedi.
      - Downgrade → kolonlar yok; tekrar upgrade → 4 eşleme ve açılar geri geliyor.
  13. *`JOB_REGISTRY` adları değişmedi* (`TKM_SEGMENT_COLLECT_INTERVAL_MINUTES=5` ile):
      ```
      $ TKM_SEGMENT_COLLECT_INTERVAL_MINUTES=5 python -m src.services.job_manager   (ad + zamanlama sütunları)
      generate_predictions                Her saat :07
      collect_weather                     Günde 4 kez (00:30, 06:30, 12:30, 18:30)
      collect_segment_traffic             Her 5 dakikada bir
      sync_tunnel_segments                Günlük 03:00 + worker başlangıcında
      sync_segment_geometry               Haftalık Pazartesi 04:00
      archive_segment_traffic             Her saat :10
      cleanup_archived_data               Her saat :30
      write_daily_manifest                Her gece 00:20
      backup_schema_metadata              Haftalık Pazar 03:00
      monitor_system                      Her 5 dakikada bir (:02, :07, …)
      daily_summary                       Her gün 06:00 UTC (09:00 İstanbul)
      refresh_calendar_overrides          Her saat :05
      aggregate_segment_bins              Her 15 dakikada (:01, :16, :31, :46)
      materialize_location_measurements   Her saat :05
      backfill_location_measurements      Her saat :25
      export_daily_segment_bins           Her gece 00:40
      ```
      İlk 12 satır Faz 2 ile aynı ad ve sırada (yalnız `generate_predictions` zamanı :07). Yeni 4
      job sona eklendi. `location_startup_catchup` cron değil, yalnız `functions` listesinde.
- **Canlıya alırken yapılacak tek seferlik işler:**
  1. ~~**Prod `csv_seed` saat kayması kontrolü**~~ — **gerek kalmadı** (Faz 3b başı): prod'da
     `traffic_measurements` tamamen boş (admin panelinde exact count 0), kayık satır yok.
     Aşağıdaki sorgu yalnız kayıt için duruyor. (bulgu 3) Pi'de `psql`:
     ```sql
     SELECT (m.time AT TIME ZONE 'Europe/Istanbul') AS yerel, m.average_speed
     FROM traffic_measurements m JOIN traffic_locations l ON l.id = m.location_id
     WHERE l.code = 'FSM_AVRUPA_DONUS' AND m.source = 'csv_seed'
       AND m.time >= '2025-11-20 04:00+03' AND m.time < '2025-11-20 13:00+03'
     ORDER BY 1;
     ```
     CSV'de 2025-11-20 sabahı 05:00 = 109, 06:00 = 88, 07:00 = 83.
     - 88 06:00 satırındaysa kayma yok.
     - 09:00 satırındaysa 2025 satırları 3 saat kayık. Canlı tahmini etkilemez; Faz 5 eğitimi
       DB'den okumadan önce düzeltilmeli ya da yeniden seed edilmeli.
  2. **`/var/lib/traffic-archive/tmp`** worker container'ında yazılabilir olmalı. Volume zaten
     `/var/lib/traffic-archive`'e bağlı; klasörü job kendisi oluşturur, yalnız izin kontrolü.
  3. **Bir hafta sonra** Pi'de `python -m src.scripts.source_diff_report --days 7` çıktısını Faz 5
     girdisi olarak bana ver.
  4. Deploy'da `migrate` servisi 0017'yi kendisi uygular; logda yalnız `Running upgrade 0016 -> 0017`
     görülmeli.
  5. Deploy'dan birkaç saat sonra kontrol:
     - `/api/v1/health` → `location_data_age_hours` 4 lokasyon için < 2;
     - worker logunda `Açılış catch-up bitti` ve her saat `gerçek ölçüm kullanıldı`;
     - `backfill_location_measurements` logunda "eksik" sayısı her saat azalmalı.
     B2'den saatte en fazla 1 gün çekildiği için son 8 günün lag geçmişi ~8–10 saatte, elle
     hiçbir şey yapmadan tamamlanır.
- **Açık kalan riskler:**
  1. **Tahminler belirgin değişecek** (saat düzeltmesi + hava durumu + TKM lag'leri). TKM'nin
     sistematik düşük seviyesi (3.8) tahminleri bir miktar aşağı çeker. Faz 5'e kadar kabul
     edilen durum.
  2. **Eşlemesiz 8 lokasyon 3b'ye kadar degraded** (güven 0.3, seasonal fallback); eskiden kendi
     tahminleriyle besleniyordu. Bilinçli: gerçek veri olmadan özyinelemenin kendini beslemesi
     daha kötü.
  3. **B2 backfill zaman aşımı:** `asyncio.to_thread` iptal edilemez. Job 30 dk'yı aşarsa indirme
     thread'de sürer. `in_progress` işareti aynı günün 6 saat içinde paralel başlatılmasını
     engeller; klasörü thread kendisi temizler. Yine de o süre boyunca 512 MB'lık DuckDB işi
     worker belleğinde kalır.
  4. **Export belleği:** tam gün export'ta tepe RSS ~450 MB (dev ölçümü). Worker limiti 1536 MB.
     00:40'ta başka ağır iş yok (arşiv :10, cleanup :30). Faz 6'da segment tahmini aynı process'e
     gelince yeniden ölçülmeli.
  5. **15 Temmuz yön tutarsızlığı** (bulgu 4) çözülmedi, yalnız belgelendi. 3.3 saklı açıyı referans
     alacağı için çalışmasını etkilemez.
  6. Materialize ve backfill'in Pi'deki süreleri ölçülmedi (dev'de < 0.1 sn). Sorgular 4 segment ve
     2 saat / eksik pencereyle sınırlı.

### Faz 3b — Kalan 8 lokasyonun eşlemesi ve eşlemenin kendini koruması
- **Branch / PR:** `faz-3b-esleme` (`main` @ `f95d224`'dan; adım 2'de Faz 4a merge'ü sonrası
  `main` @ `27607de`'ye rebase edildi) ·
  https://github.com/oguzhangkckc/python-traffic-prediction/pull/10
- **Durum: adım 2 bitti** (eşlemeler, migration 0019, 15 Temmuz geçmişi, 3.3). Adım 1'in metni
  aşağıda olduğu gibi duruyor; adım 2 raporu bu bölümün sonunda.
- **Yapılanlar (adım 1):**
  - **3a borcu: migration'lar uygulama koduna bağlı değil** (commit `4867179`).
    - `0017_add_location_segment_mapping`: `bearing_statement()` importu kaldırıldı. SQL, 0017
      yazıldığı andaki metniyle `_BEARING_SQL` sabiti olarak migration'ın içinde.
    - `0011_align_locations_to_segments`: `alignment_statements()` için aynısı yapıldı
      (`_ALIGNMENT_SQL`, 4 UPDATE). Bkz. sapma 1.
    - Sabit metinlerin fonksiyon çıktılarıyla birebir aynı olduğu doğrulandı. Prod'da davranış
      değişmez.
    - `location_alignment` yerinde duruyor; `sync_segment_geometry`, worker açılışı ve 3.3 job'u onu
      kullanır.
    - Yeni test `tests/unit/test_migrate.py::test_migrations_do_not_import_application_code`:
      `migrations/versions/*.py`'nin AST'sinde `src` / `src.*` importu varsa düşer. `main`'deki
      0011 ve 0017'yi yakaladığı `git show main:…` dosyalarıyla doğrulandı.
    - Dev'de kendini toparlama yolu denendi: `alembic downgrade 0010`, ardından
      `python -m src.scripts.migrate` 0010 → 0017'yi temiz koştu. Lokasyon koordinatları önce ve
      sonra aynı.
  - **Prod'da şema downgrade edilmez.** Faz 7.6'daki geri dönüş, eski kodun ileri şemayla
    çalışmasına dayanır. Nedeni bu denemede görüldü: dev'de 0015'in downgrade'i
    `segment_traffic_15m`'i düşürdü. Veri ham tablodan `aggregate_segment_bins_catchup` ile yeniden
    özetlendi (78.551 satır).
  - **Aday aracı** (commit `8b82c86`).
    - `src/services/location_mapping.py` (yeni, saf fonksiyonlar): haversine, ilk → son koordinattan
      pusula açısı (`location_alignment`'taki SQL ile aynı tanım), açı farkı, pusula etiketi,
      polyline uzunluğu, noktanın polyline'a uzaklığı, `find_candidates`. 3.3 job'u da bunları
      kullanacak.
    - `src/scripts/find_nearest_segments.py` yeniden yazıldı. `--api <site>` ile yalnız herkese
      açık salt okunur uçlardan, argümansız dev DB'den okur.
    - `tests/unit/test_location_mapping.py` (6 test).
  - **Bin deposu, B2 arşivinden Mac'te üretildi** (kullanıcı izniyle, `b2s3` remote'u, yalnız
    okuma). `ingest-b2 --from 2026-11-14 --to 2026-12-16`:
    - 33 UTC günü, 37,6 milyon 15 dk bin satırı, 164 MB.
    - Eksik saat yalnız 2026-11-14 00–10 UTC; arşiv o gün 11:00'de başlıyor.
    - 32 gün 172 sn sürdü, tepe RSS 1,17 GB (threads 2, DuckDB `memory_limit` 1.5GB).
    - `segment_bins/` `.gitignore`'da. Pi'ye kopyalama adımı `docs/ops.md` → "Bin deposunu Pi dışında
      üretip kopyalama".
  - **Plan 5.1'e not:** retrain job'u yetersiz geçmiş gördüğünde arşivden (bin deposu → B2,
    çalıştırma başına sınırlı gün) geriye doğru doldursun. Tasarım Faz 5'te.
  - **3a raporu:** tek seferlik iş 1 "gerek kalmadı" olarak işaretlendi, çünkü prod'da
    `traffic_measurements` boş.

#### Faz 3b — Aday segment tablosu (seçim için)

**Veri.** Bin deposu: 14.11.2026 03:00 – 17.12.2026 02:45 İstanbul, 34 yerel gün (24 hafta içi, 10 hafta sonu; ilk/son gün kısmi). Dışlanan: 16.12 19:00–21:30. Son hız: 17.12 14:07 anlık görüntüsü.
- Hızlar B2 arşivinden üretilen bin deposundan geldi. Geometri, adayların listesi ve "son hız"
  sitenin herkese açık uçlarından (`/segments/geometry`, `/segments/traffic`). Prod DB'ye
  bağlanılmadı.
- 2026-12-16 19:00–21:30 (yerel) TKM kısmi veri dönemi dışlandı.

**Yöntem: seviye değil şekil, gün gün.** Her aday (ya da ardışık segment grubu) ve her yerel gün
için iki ölçüt hesaplanır.
- *Profil.* Lokasyonun gidiş ve dönüş modellerinin `seasonal_mean`'i: yerel saat × haftanın günü,
  bin ortasına saat ortaları arasında doğrusal.
- *Korelasyon.* Günün 15 dk serisi ile iki profil korelasyonu karşılaştırılır:
  Δr = r gidiş − r dönüş. Günlük medyanı r < 0.50 olan aday "profile benzemiyor" sayılır.
- *Zirve düşüş oranı.* Oran = akşam (16:30–19:30) ve sabah (06:30–10:30) en düşük hız (45 dk
  medyan) / gece (01:00–04:30) medyanı. Gece medyanı serbest akış, yani gün içi maksimum.
  - Oran payı = (adayın oranlarının dönüş profilininkine uzaklığı) − (gidiş profilininkine
    uzaklığı). Pozitifse gidişe yakın.
  - Seviyeden bağımsızdır; TKM–dedektör farkı (TKM gece 12–19 km/s düşük) etkilemez.
- *Bir ölçütün yön vermesi için iki koşul var:*
  - günlük skorların medyanı eşiği geçmeli: Δr için 0.15, oran payı için 0.10;
  - günlerin ≥ 2/3'ü medyanla aynı işarette olmalı. Tablolarda `(tutarlılık %)` budur.
  - Ayrıca en az 10 hafta içi / 4 hafta sonu günü gerekir; yoksa "veri yetersiz".
- *Hafta içi ve hafta sonu ayrı hesaplanır.* İki ölçüt aynı yönde ise o yön; biri yön, öbürü
  belirsizse "X? (tek ölçüt)"; çelişiyorsa ya da ikisi de zayıfsa **belirsiz**.
  - Şekil kararı hafta içinden gelir.
  - Hafta sonu ters yönü gösteriyorsa "belirsiz (hafta içi / sonu çelişiyor)".
- *Çift ataması.* Karşı şeritler birlikte değerlendirilir: "A gidiş, B dönüş" ile takas
  karşılaştırılır.
  - Eşikler tekli eşiklerin iki katı: korelasyon payı 0.30, oran payı 0.20.
  - Çift içi seviye farkı (yavaş şerit eğitimde de yavaş yön mü) yalnız ek bilgi olarak gösterilir.
    Ortak ofset bu farkta sadeleşir, ama darboğazın konumuna duyarlıdır (bkz. 15 Temmuz).
- *Eşikler aday verisine bakılmadan sabitlendi.* Önce mevcut 4 eşlemenin 24 saatlik `/comparison`
  verisiyle belirlendi, validasyondan sonra da değiştirilmedi.
- *Geometri ikinci kanıt.*
  - Köprülerde gidiş = Avrupa → Anadolu.
  - D100 Kozyatağı/Kartal'da gidiş = doğu. Dayanağı eğitim profilleri: gidiş akşam, dönüş sabah
    yoğun, yani şehirden çıkış. Eksen, 0011'in hizaladığı 314 / 325'in açısı.
  - Çağlayan ve Kumkapı için önsel yok.
  - Açı beklenen yöne ≤ 60° ise "gidiş yönü", ≥ 120° ise "dönüş yönü". Şekil kararı ile çelişirse
    **⚠ çelişki** yazar.
- *Yan yol/rampa işareti* (`yol` sütunu): uzunluk < 150 m, gece serbest akışı noktadaki en hızlı
  adayın %75'inin altında ya da yön eksene dik.

**Referans noktası sorunu.** Gerçek dedektör konumları bilinmiyor.
- 0011, lokasyonları 11746 / 2091 / 10314 / 325'in orta noktalarına taşıdı; prod'daki değerler
  bunlar.
- 0010 noktası bunlardan 765 / 242 / 661 / 625 m uzakta.
- Aday listesi iki noktanın ±200 m'sini kapsar. `*` 200 m'nin dışını gösterir.

**Beklenen yön** (eğitim verisi, tatil olmayan hafta içi, en düşük saatlik hız):

| Lokasyon | Gidiş | Dönüş |
|---|---|---|
| FSM | akşam 17:00 = 34 | sabah 07:00 = 84, akşam 68 |
| 15 Temmuz | akşam 40 (12–22 arası uzun) | sabah 56, akşam 49 |
| Çağlayan | sabah 08:00 = 43; 18:00 = 62 | akşam 18:00 = 31 |
| Kumkapı | hafif dipler (oran 0.85 / 0.89) | düz (oran 1.00 / 1.01) |
| Kozyatağı | akşam 18:00 = 14 | sabah 10:00 = 50, akşam 43 |
| Kartal | akşam 18:00 = 51 | sabah 07:00 = 54 |

##### Yöntem doğrulaması: mevcut 4 eşleme

- FSM_AVRUPA profili (hafta içi medyan): gidiş: gece 105, akşam/gece 0.32, sabah/gece 0.80; dönüş: gece 112, akşam/gece 0.61, sabah/gece 0.76
- D100_15TEMMUZ_AVRUPA profili (hafta içi medyan): gidiş: gece 90, akşam/gece 0.44, sabah/gece 0.63; dönüş: gece 91, akşam/gece 0.57, sabah/gece 0.61

| segment | uzaklık 0011 / 0010 (m) | açı (°) | uzunluk (m) | ilçe | serbest akış | yol | gün h.içi / h.sonu | h.içi r gidiş / dönüş | h.içi Δr medyan (tutarlılık) | h.içi oran payı medyan (tutarlılık) | hafta içi | hafta sonu | şekil kararı | geometri | uyum | son hız |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 472 | eşlemeli (gidiş) | 87 D | 1309 | SARIYER | 92 | ana yol | 23 / 9 | 0.91 / 0.75 | +0.14 (%96) | +0.29 (%96) | gidiş? (tek ölçüt) | gidiş? (tek ölçüt) | **gidiş? (tek ölçüt)** | gidiş yönü | ✓ | 63 |
| 10472 | eşlemeli (dönüş) | 267 B | 1306 | SARIYER | 94 | ana yol | 23 / 9 | 0.34 / 0.82 | -0.45 (%100) | -0.25 (%91) | dönüş | belirsiz (ayrışma zayıf) | **dönüş** | dönüş yönü | ✓ | 66 |
| 10444 | eşlemeli (gidiş) | 322 KB | 1029 | - | 79 | ana yol | 23 / 9 | 0.57 / 0.76 | -0.17 (%96) | +0.05 (%78) | dönüş? (tek ölçüt) | gidiş? (tek ölçüt) | **belirsiz (hafta içi / sonu çelişiyor)** | dönüş yönü |  | 35 |
| 444 | eşlemeli (dönüş) | 142 GD | 1030 | - | 82 | ana yol | 23 / 9 | 0.82 / 0.75 | +0.12 (%96) | -0.09 (%100) | belirsiz (ayrışma zayıf) | dönüş? (tek ölçüt) | **dönüş? (yalnız hafta sonu)** | gidiş yönü | ⚠ çelişki | 63 |

| lokasyon | A (gidiş) / B | gün h.içi / h.sonu | h.içi korelasyon payı A−B (tutarlılık) | h.içi oran payı (tutarlılık) | hafta içi | hafta sonu | çift içi seviye farkı TKM / profil (h.içi) | seviye sırasına göre |
|---|---|---|---|---|---|---|---|---|
| FSM_AVRUPA | 472 / 10472 | 23 / 9 | +0.52 (%100) | +0.51 (%100) | **472 gidiş** | belirsiz (ayrışma zayıf) | -0.78 / -17.99 | 472 gidiş |
| D100_15TEMMUZ_AVRUPA | 10444 / 444 | 23 / 9 | -0.27 (%100) | +0.15 (%78) | **belirsiz (ayrışma zayıf)** | 10444 gidiş? (tek ölçüt) | -14.60 / -13.27 | 10444 gidiş |

Validasyonun sonucu şöyle:
- **FSM doğru çıktı.**
  - 472 tek başına "gidiş? (tek ölçüt)": oran payı +0.29, günlerin %96'sı. Korelasyon medyanı
    +0.14, eşik 0.15'in hemen altında, ama günlerin %96'sı aynı işarette.
  - 10472 iki ölçütle de dönüş.
  - Çift olarak "472 gidiş": iki ölçüt de günlerin %100'ünde.
- Yöntem hiçbir eşlemeli segmente yanlış yön vermedi. Eşikler muhafazakâr kalıyor. FSM'nin hafta
  sonu belirsiz; hafta sonu profilleri az ayrışıyor.

Hafta içi ortalama gün, her seri kendi gece medyanına oranlı (FSM):

| saat | 472 | 10472 | profil gidiş | profil dönüş |
|---|---|---|---|---|
| 05 | 1.03 | 0.98 | 0.98 | 0.96 |
| 06 | 0.98 | 0.79 | 0.93 | 0.84 |
| 07 | 0.88 | 0.59 | 0.88 | 0.78 |
| 08 | 0.91 | 0.59 | 0.88 | 0.78 |
| 09 | 0.88 | 0.62 | 0.85 | 0.77 |
| 10 | 0.81 | 0.60 | 0.80 | 0.76 |
| 11 | 0.77 | 0.62 | 0.76 | 0.75 |
| 12 | 0.75 | 0.63 | 0.68 | 0.75 |
| 13 | 0.73 | 0.64 | 0.61 | 0.75 |
| 14 | 0.65 | 0.68 | 0.50 | 0.76 |
| 15 | 0.57 | 0.74 | 0.38 | 0.77 |
| 16 | 0.50 | 0.72 | 0.35 | 0.75 |
| 17 | 0.39 | 0.65 | 0.33 | 0.67 |
| 18 | 0.39 | 0.62 | 0.34 | 0.64 |
| 19 | 0.48 | 0.72 | 0.37 | 0.75 |
| 20 | 0.61 | 0.84 | 0.44 | 0.83 |
| 21 | 0.73 | 0.91 | 0.56 | 0.85 |
| 22 | 0.83 | 0.94 | 0.70 | 0.87 |

##### 15 Temmuz etiket/geometri çelişkisi: veri hangi yönde çözüyor

- **Geometri.** 444 köprünün üstünde Avrupa → Anadolu gidiyor (142°, ilçe boş = su üstü). 10444
  Anadolu → Avrupa (322°). Etikette 10444 gidiş (`avrupa_to_anadolu`), yani geometriye göre ters.
- **3a'nın seviye analizi (MAE) mevcut etiketi destekliyordu.** Çift içi seviye farkı da aynı
  yönde: 10444, 444'ten 14.6 km/s yavaş; profilde gidiş dönüşten 13.3 km/s yavaş.
- **Şekil ters yönü söylüyor.** Köprü yaklaşımındaki segmentler de eklenince tablo netleşiyor
  (443 / 442: Beşiktaş tarafı, Avrupa → Anadolu; 10443 / 10442 karşı şerit).

| saat | 443 | 444 | 10444 | 10443 | profil gidiş | profil dönüş |
|---|---|---|---|---|---|---|
| 05 | 1.02 | 1.01 | 0.98 | 0.99 | 1.00 | 0.97 |
| 06 | 0.95 | 0.95 | 0.67 | 0.80 | 0.94 | 0.84 |
| 07 | 0.80 | 0.78 | 0.48 | 0.61 | 0.77 | 0.76 |
| 08 | 0.77 | 0.82 | 0.40 | 0.47 | 0.67 | 0.65 |
| 09 | 0.73 | 0.81 | 0.44 | 0.55 | 0.69 | 0.70 |
| 10 | 0.75 | 0.82 | 0.46 | 0.60 | 0.68 | 0.78 |
| 11 | 0.75 | 0.82 | 0.48 | 0.66 | 0.64 | 0.81 |
| 12 | 0.68 | 0.78 | 0.48 | 0.64 | 0.52 | 0.80 |
| 13 | 0.65 | 0.78 | 0.48 | 0.64 | 0.47 | 0.79 |
| 14 | 0.61 | 0.76 | 0.51 | 0.67 | 0.45 | 0.78 |
| 15 | 0.64 | 0.76 | 0.63 | 0.71 | 0.45 | 0.77 |
| 16 | 0.63 | 0.77 | 0.68 | 0.74 | 0.45 | 0.76 |
| 17 | 0.61 | 0.76 | 0.54 | 0.62 | 0.44 | 0.68 |
| 18 | 0.60 | 0.74 | 0.45 | 0.49 | 0.44 | 0.58 |
| 19 | 0.60 | 0.73 | 0.59 | 0.62 | 0.44 | 0.68 |
| 20 | 0.63 | 0.76 | 0.67 | 0.71 | 0.45 | 0.76 |
| 21 | 0.63 | 0.76 | 0.74 | 0.81 | 0.47 | 0.77 |
| 22 | 0.62 | 0.76 | 0.74 | 0.82 | 0.52 | 0.77 |
| gece (km/s) | 82 | 82 | 79 | 81 | 90 | 91 |

- Gidiş profilinin ayırt edici özelliği, 12:00–22:00 arası uzun yavaşlama. Bunu yalnız
  **443 (Avrupa → Anadolu yaklaşımı)** gösteriyor: 0.60–0.68.
- Köprünün üstü (444) darboğazdan sonra geldiği için gün boyu ~0.75–0.82'de düz kalıyor. 444'ün
  "belirsiz" çıkmasının nedeni bu.
- **10444 / 10443 (Anadolu → Avrupa)** sabah ve akşam iki dip gösteriyor. Bu, dönüş profilinin
  şekli (daha derin).

| lokasyon | A (gidiş) / B | gün h.içi / h.sonu | h.içi korelasyon payı A−B (tutarlılık) | h.içi oran payı (tutarlılık) | hafta içi | hafta sonu | çift içi seviye farkı TKM / profil (h.içi) | seviye sırasına göre |
|---|---|---|---|---|---|---|---|---|
| D100_15TEMMUZ_AVRUPA | 10444 / 444 | 23 / 9 | -0.27 (%100) | +0.15 (%78) | **belirsiz (ayrışma zayıf)** | 10444 gidiş? (tek ölçüt) | -14.60 / -13.27 | 10444 gidiş |
| D100_15TEMMUZ_AVRUPA | 443 / 10443 | 23 / 9 | +0.39 (%100) | -0.04 (%78) | **443 gidiş? (tek ölçüt)** | belirsiz (ayrışma zayıf) | +0.61 / -13.27 | 10443 gidiş |
| D100_15TEMMUZ_AVRUPA | 443 / 10444 | 23 / 9 | +0.35 (%100) | -0.07 (%83) | **443 gidiş? (tek ölçüt)** | 10444 gidiş? (tek ölçüt) | +8.88 / -13.27 | 10444 gidiş |
| D100_15TEMMUZ_AVRUPA | 442+443 / 10443+10442 | 23 / 9 | +0.47 (%100) | +0.12 (%78) | **442+443 gidiş? (tek ölçüt)** | 442+443 gidiş? (tek ölçüt) | -7.87 / -13.27 | 442+443 gidiş |
| D100_15TEMMUZ_AVRUPA | 442+443 / 10444 | 23 / 9 | +0.38 (%100) | +0.07 (%74) | **442+443 gidiş? (tek ölçüt)** | belirsiz (ayrışma zayıf) | +4.05 / -13.27 | 10444 gidiş |
| D100_15TEMMUZ_AVRUPA | 443+444 / 10444+10443 | 23 / 9 | +0.35 (%100) | -0.13 (%74) | **443+444 gidiş? (tek ölçüt)** | 10444+10443 gidiş? (tek ölçüt) | +9.00 / -13.27 | 10444+10443 gidiş |

| lokasyon | segmentler | toplam uzunluk (m) | gürültü (km/s) | h.içi Δr medyan (tutarlılık) | h.içi oran payı (tutarlılık) | hafta içi | hafta sonu | şekil kararı | serbest akış |
|---|---|---|---|---|---|---|---|---|---|
| D100_15TEMMUZ_AVRUPA | 443 | 1030 | 1.00 | +0.19 (%100) | -0.06 (%78) | gidiş? (tek ölçüt) | gidiş? (tek ölçüt) | **gidiş? (tek ölçüt)** | 80 |
| D100_15TEMMUZ_AVRUPA | 442 + 443 | 1954 | 2.00 | +0.22 (%100) | +0.13 (%100) | gidiş | gidiş? (tek ölçüt) | **gidiş** | 83 |
| D100_15TEMMUZ_AVRUPA | 443 + 444 | 2060 | 2.00 | +0.15 (%96) | -0.09 (%96) | belirsiz (ayrışma zayıf) | dönüş? (tek ölçüt) | **dönüş? (yalnız hafta sonu)** | 81 |
| D100_15TEMMUZ_AVRUPA | 442 + 443 + 444 | 2983 | 1.67 | +0.20 (%100) | -0.02 (%57) | gidiş? (tek ölçüt) | gidiş? (tek ölçüt) | **gidiş? (tek ölçüt)** | 82 |
| D100_15TEMMUZ_AVRUPA | 10443 | 1019 | 1.00 | -0.21 (%91) | +0.05 (%70) | dönüş? (tek ölçüt) | gidiş? (tek ölçüt) | **belirsiz (hafta içi / sonu çelişiyor)** | 81 |
| D100_15TEMMUZ_AVRUPA | 10444 + 10443 | 2048 | 1.50 | -0.18 (%91) | +0.05 (%70) | dönüş? (tek ölçüt) | gidiş? (tek ölçüt) | **belirsiz (hafta içi / sonu çelişiyor)** | 79 |
| D100_15TEMMUZ_AVRUPA | 10443 + 10442 | 1947 | 2.00 | -0.24 (%91) | +0.02 (%61) | dönüş? (tek ölçüt) | gidiş? (tek ölçüt) | **belirsiz (hafta içi / sonu çelişiyor)** | 83 |
| D100_15TEMMUZ_AVRUPA | 10444 + 10443 + 10442 | 2976 | 1.67 | -0.24 (%91) | +0.02 (%61) | dönüş? (tek ölçüt) | gidiş? (tek ölçüt) | **belirsiz (hafta içi / sonu çelişiyor)** | 82 |

- **Sonuç.**
  - Şekil verisi çelişkiyi **geometri yönünde** çözüyor: Avrupa → Anadolu = gidiş, etiket tanımıyla
    da tutarlı. Bu, mevcut eşlemenin (10444 = gidiş) ters olduğu anlamına geliyor.
  - En tutarlı seçenek ayna çift **442+443 gidiş / 10443+10442 dönüş**. Korelasyon payı +0.47,
    günlerin %100'ünde. Hafta sonu ve çift içi seviye sırası da aynı yönde. Oran payı +0.12, eşik
    0.20'nin altında, bu yüzden etiket "tek ölçüt".
  - 3a'daki seviye kanıtı ters yönü söylüyordu, çünkü köprü üstü segmentler darboğazın farklı
    tarafında kalıyor. Gidiş kuyruğu köprüden önce oluşuyor; dönüşte sıkışma köprünün üstünde
    görünüyor.
  - **Karar sizin.** Değiştirilirse 0018, 15 Temmuz için eski değerlere guard'lı bir UPDATE yazar.
    Saklı `segment_bearing` de yeniden hesaplanır.

##### Seçim için özet

| Lokasyon | Önerilen gidiş | Önerilen dönüş | Kanıt | Güven | Not |
|---|---|---|---|---|---|
| CAGLAYAN | `[1746]` | `[11746]` | Çift: iki ölçüt (%96 / %91). Tek: 11746 dönüş (iki ölçüt), 1746 gidiş? (tek ölçüt) | yüksek | 0011 noktasında (1 / 23 m), ana yol (serbest akış 80 / 88). Gidiş = doğu (86°). Ardışık segment iyileştirmiyor |
| KUMKAPI | `[2095]` | `[12095]` | Yalnız çift: iki ölçüt %100 + seviye sırası. Tek segment belirsiz: dönüş profili düz, korelasyon anlamsız | orta–düşük | 0011 noktasına 25 / 7 m. 0011'in hizaladığı 2091 paralel bir yol; 2090/2091 çifti belirsiz. Haritada hangi yolun dedektör yolu olduğu doğrulanmalı |
| D100_KOZYATAGI | `[314]` (alternatif `[313, 314]`) | `[10314]` | Çift: iki ölçüt %100 + seviye sırası. Tek: 314 gidiş (iki ölçüt), 10314 dönüş? (tek ölçüt). Geometri ✓ | yüksek | 0011 noktasında. 3165/3166 paralel yol (serbest akış 76 / 68) |
| D100_KARTAL | `[325]` | `[10325]` | Çift: "325 gidiş? (tek ölçüt)", oran +0.25 (%78). Geometri ✓. Seviye sırası ters | düşük–orta | İki yönün profili çok benzer (akşam/gece 0.60 / 0.65). Ardışık segment ayrışmayı artırmıyor |
| D100_15TEMMUZ (değişiklik önerisi) | mevcut `[10444]` → `[442, 443]` | mevcut `[444]` → `[10443, 10442]` | Ayna çift: korelasyon %100, hafta sonu ve seviye aynı yönde. Geometri ✓ | orta | Yukarıdaki alt başlık. Değişmezse mevcut eşleme kalır |
| FSM | değişiklik yok | değişiklik yok | Validasyon | | |

Seçim biçimi: lokasyon başına `KOD: [segment, …]`. Ardışık segmentler dizi olarak yazılabilir;
materialize ortalamasını alır.

##### Çift ataması

| lokasyon | A (gidiş) / B | gün h.içi / h.sonu | h.içi korelasyon payı A−B (tutarlılık) | h.içi oran payı (tutarlılık) | hafta içi | hafta sonu | çift içi seviye farkı TKM / profil (h.içi) | seviye sırasına göre |
|---|---|---|---|---|---|---|---|---|
| CAGLAYAN | 1746 / 11746 | 23 / 9 | +0.61 (%96) | +0.49 (%91) | **1746 gidiş** | 1746 gidiş? (tek ölçüt) | -11.55 / +2.25 | 11746 gidiş |
| KUMKAPI | 2095 / 12095 | 21 / 9 | +0.50 (%100) | +0.31 (%100) | **2095 gidiş** | 2095 gidiş? (tek ölçüt) | -20.80 / -1.24 | 2095 gidiş |
| KUMKAPI | 2096 / 12096 | 21 / 9 | +0.04 (%62) | -0.16 (%100) | **belirsiz (ayrışma zayıf)** | belirsiz (ayrışma zayıf) | +2.18 / -1.25 | 12096 gidiş |
| KUMKAPI | 2090 / 2091 | 23 / 9 | -0.05 (%74) | -0.08 (%64) | **belirsiz (ayrışma zayıf)** | belirsiz (ayrışma zayıf) | +4.72 / -1.43 | 2091 gidiş |
| D100_KOZYATAGI | 314 / 10314 | 23 / 9 | +0.51 (%100) | +0.39 (%100) | **314 gidiş** | 314 gidiş? (tek ölçüt) | +9.40 / +2.16 | 314 gidiş |
| D100_KOZYATAGI | 3165 / 3166 | 23 / 9 | +0.30 (%96) | +0.33 (%100) | **3165 gidiş** | belirsiz (ayrışma zayıf) | +8.28 / +2.16 | 3165 gidiş |
| D100_KARTAL | 325 / 10325 | 23 / 9 | +0.08 (%83) | +0.25 (%78) | **325 gidiş? (tek ölçüt)** | 325 gidiş? (tek ölçüt) | -5.76 / +11.15 | 10325 gidiş |

##### Ardışık segment seçenekleri

"Gürültü" = ardışık 15 dk bin'leri arasındaki farkın medyan mutlak değeri (km/s). Hızlar tam sayı
medyanı olduğu için kaba bir ölçü.

| lokasyon | segmentler | toplam uzunluk (m) | gürültü (km/s) | h.içi Δr medyan (tutarlılık) | h.içi oran payı (tutarlılık) | hafta içi | hafta sonu | şekil kararı | serbest akış |
|---|---|---|---|---|---|---|---|---|---|
| CAGLAYAN | 1746 | 1013 | 2.00 | +0.18 (%65) | +0.20 (%74) | gidiş? (tek ölçüt) | gidiş? (tek ölçüt) | **gidiş? (tek ölçüt)** | 80 |
| CAGLAYAN | 1746 + 1745 | 1529 | 2.00 | +0.16 (%61) | +0.20 (%65) | belirsiz (ayrışma zayıf) | gidiş | **gidiş? (yalnız hafta sonu)** | 85 |
| CAGLAYAN | 11746 | 1028 | 2.00 | -0.40 (%100) | -0.40 (%91) | dönüş | belirsiz (ayrışma zayıf) | **dönüş** | 88 |
| CAGLAYAN | 11745 + 11746 | 1539 | 2.00 | -0.38 (%100) | -0.33 (%83) | dönüş | belirsiz (ayrışma zayıf) | **dönüş** | 86 |
| KUMKAPI | 2091 | 510 | 3.00 | +0.28 (%100) | +0.26 (%100) | belirsiz (profile benzemiyor) | belirsiz (profile benzemiyor) | **belirsiz (profile benzemiyor)** | 54 |
| KUMKAPI | 10518 + 2091 | 1074 | 1.50 | +0.31 (%100) | +0.25 (%96) | gidiş | belirsiz (profile benzemiyor) | **gidiş** | 42 |
| KUMKAPI | 2091 + 2089 | 1261 | 1.50 | +0.42 (%91) | +0.20 (%91) | belirsiz (profile benzemiyor) | belirsiz (ayrışma zayıf) | **belirsiz (profile benzemiyor)** | 69 |
| KUMKAPI | 10518 + 2091 + 2089 | 1824 | 1.00 | +0.43 (%91) | +0.13 (%91) | belirsiz (profile benzemiyor) | belirsiz (ayrışma zayıf) | **belirsiz (profile benzemiyor)** | 56 |
| KUMKAPI | 2090 | 519 | 3.00 | +0.23 (%96) | +0.18 (%95) | belirsiz (profile benzemiyor) | belirsiz (profile benzemiyor) | **belirsiz (profile benzemiyor)** | 57 |
| KUMKAPI | 2088 + 2090 | 1262 | 2.00 | +0.50 (%100) | +0.19 (%100) | gidiş | dönüş? (tek ölçüt) | **belirsiz (hafta içi / sonu çelişiyor)** | 68 |
| KUMKAPI | 2090 + 518 | 1076 | 1.50 | +0.21 (%91) | +0.14 (%86) | belirsiz (profile benzemiyor) | belirsiz (profile benzemiyor) | **belirsiz (profile benzemiyor)** | 42 |
| KUMKAPI | 2088 + 2090 + 518 | 1820 | 1.33 | +0.50 (%100) | +0.18 (%100) | gidiş | dönüş? (tek ölçüt) | **belirsiz (hafta içi / sonu çelişiyor)** | 54 |
| KUMKAPI | 2095 | 967 | 1.00 | +0.57 (%100) | +0.20 (%100) | gidiş | dönüş? (tek ölçüt) | **belirsiz (hafta içi / sonu çelişiyor)** | 52 |
| KUMKAPI | 2094 + 2095 | 1552 | 1.50 | +0.56 (%100) | +0.17 (%100) | gidiş | dönüş? (tek ölçüt) | **belirsiz (hafta içi / sonu çelişiyor)** | 64 |
| KUMKAPI | 2095 + 2096 | 1961 | 1.00 | +0.60 (%100) | +0.15 (%100) | gidiş | dönüş? (tek ölçüt) | **belirsiz (hafta içi / sonu çelişiyor)** | 57 |
| KUMKAPI | 2094 + 2095 + 2096 | 2547 | 1.00 | +0.57 (%100) | +0.16 (%100) | gidiş | dönüş? (tek ölçüt) | **belirsiz (hafta içi / sonu çelişiyor)** | 63 |
| KUMKAPI | 12095 | 972 | 1.00 | -0.03 (%52) | -0.13 (%86) | belirsiz (profile benzemiyor) | belirsiz (profile benzemiyor) | **belirsiz (profile benzemiyor)** | 67 |
| KUMKAPI | 12096 + 12095 | 1961 | 1.00 | +0.22 (%95) | +0.00 (%52) | belirsiz (profile benzemiyor) | dönüş? (tek ölçüt) | **dönüş? (yalnız hafta sonu)** | 64 |
| KUMKAPI | 12095 + 12094 | 1562 | 0.50 | -0.08 (%57) | -0.18 (%95) | belirsiz (profile benzemiyor) | belirsiz (profile benzemiyor) | **belirsiz (profile benzemiyor)** | 68 |
| KUMKAPI | 12096 + 12095 + 12094 | 2551 | 0.67 | +0.17 (%76) | -0.10 (%86) | belirsiz (profile benzemiyor) | belirsiz (profile benzemiyor) | **belirsiz (profile benzemiyor)** | 65 |
| D100_KOZYATAGI | 314 | 996 | 2.00 | +0.22 (%100) | +0.33 (%100) | gidiş | belirsiz (ayrışma zayıf) | **gidiş** | 92 |
| D100_KOZYATAGI | 313 + 314 | 1986 | 2.00 | +0.22 (%100) | +0.35 (%100) | gidiş | gidiş? (tek ölçüt) | **gidiş** | 92 |
| D100_KOZYATAGI | 314 + 315 | 1993 | 2.25 | +0.17 (%100) | +0.27 (%100) | gidiş | belirsiz (ayrışma zayıf) | **gidiş** | 94 |
| D100_KOZYATAGI | 313 + 314 + 315 | 2982 | 2.00 | +0.19 (%100) | +0.28 (%100) | gidiş | belirsiz (ayrışma zayıf) | **gidiş** | 93 |
| D100_KOZYATAGI | 10314 | 977 | 2.00 | -0.28 (%100) | -0.00 (%57) | dönüş? (tek ölçüt) | dönüş? (tek ölçüt) | **dönüş? (tek ölçüt)** | 86 |
| D100_KOZYATAGI | 10315 + 10314 | 1972 | 1.50 | -0.30 (%100) | +0.14 (%91) | belirsiz (ölçütler çelişiyor) | dönüş? (tek ölçüt) | **dönüş? (yalnız hafta sonu)** | 87 |
| D100_KOZYATAGI | 10314 + 10313 | 1991 | 2.00 | -0.25 (%100) | +0.08 (%70) | dönüş? (tek ölçüt) | dönüş? (tek ölçüt) | **dönüş? (tek ölçüt)** | 88 |
| D100_KOZYATAGI | 10315 + 10314 + 10313 | 2985 | 1.67 | -0.28 (%100) | +0.14 (%91) | belirsiz (ölçütler çelişiyor) | dönüş? (tek ölçüt) | **dönüş? (yalnız hafta sonu)** | 88 |
| D100_KARTAL | 325 | 998 | 1.00 | -0.00 (%52) | +0.11 (%87) | gidiş? (tek ölçüt) | gidiş? (tek ölçüt) | **gidiş? (tek ölçüt)** | 87 |
| D100_KARTAL | 324 + 325 | 1995 | 1.50 | +0.05 (%83) | +0.11 (%83) | gidiş? (tek ölçüt) | gidiş? (tek ölçüt) | **gidiş? (tek ölçüt)** | 88 |
| D100_KARTAL | 325 + 326 | 1993 | 1.00 | +0.01 (%52) | +0.10 (%87) | gidiş? (tek ölçüt) | gidiş? (tek ölçüt) | **gidiş? (tek ölçüt)** | 86 |
| D100_KARTAL | 324 + 325 + 326 | 2989 | 1.33 | +0.04 (%70) | +0.10 (%87) | gidiş? (tek ölçüt) | gidiş? (tek ölçüt) | **gidiş? (tek ölçüt)** | 88 |
| D100_KARTAL | 10325 | 995 | 2.00 | -0.10 (%74) | -0.11 (%78) | dönüş? (tek ölçüt) | dönüş? (tek ölçüt) | **dönüş? (tek ölçüt)** | 98 |
| D100_KARTAL | 10326 + 10325 | 1994 | 2.50 | -0.12 (%78) | -0.09 (%74) | belirsiz (ayrışma zayıf) | dönüş? (tek ölçüt) | **dönüş? (yalnız hafta sonu)** | 101 |
| D100_KARTAL | 10325 + 10324 | 1993 | 2.00 | -0.04 (%74) | -0.11 (%74) | dönüş? (tek ölçüt) | dönüş | **dönüş? (tek ölçüt)** | 95 |
| D100_KARTAL | 10326 + 10325 + 10324 | 2991 | 2.33 | -0.07 (%74) | -0.11 (%78) | dönüş? (tek ölçüt) | dönüş | **dönüş? (tek ölçüt)** | 98 |

##### Tüm adaylar

Sütunlar: uzaklık (0011 / 0010 noktasına); serbest akış = gece medyanlarının medyanı; günler =
korelasyon için geçerli hafta içi / hafta sonu günü; son hız = 17.12 14:07 anlık görüntüsü.

<details><summary>CAGLAYAN / CAGLAYAN_DONUS — 35 aday (iki noktanın ±200 m'si)</summary>

- profil (hafta içi medyan): gidiş: gece 84, akşam/gece 0.55, sabah/gece 0.51; dönüş: gece 83, akşam/gece 0.39, sabah/gece 0.86

| segment | uzaklık 0011 / 0010 (m) | açı (°) | uzunluk (m) | ilçe | serbest akış | yol | gün h.içi / h.sonu | h.içi r gidiş / dönüş | h.içi Δr medyan (tutarlılık) | h.içi oran payı medyan (tutarlılık) | hafta içi | hafta sonu | şekil kararı | geometri | uyum | son hız |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1746 | 1 / 500* | 86 D | 1013 | KAĞITHANE | 80 | ana yol | 23 / 9 | 0.77 / 0.63 | +0.18 (%65) | +0.20 (%74) | gidiş? (tek ölçüt) | gidiş? (tek ölçüt) | **gidiş? (tek ölçüt)** | önsel yok |  | 78 |
| 2216 | 11 / 494* | 76 D | 592 | KAĞITHANE | 54 | yan yol/rampa? (düşük serbest akış) | 23 / 9 | 0.67 / 0.31 | +0.40 (%70) | +0.13 (%83) | gidiş | gidiş? (tek ölçüt) | **gidiş** | önsel yok |  | 52 |
| 13916 | 659* / 19 | 177 G | 267 | KAĞITHANE | 22 | yan yol/rampa? (düşük serbest akış) | 5 / 0 | -0.02 / -0.20 | +0.13 (%80) | - (-) | veri yetersiz | veri yetersiz | **veri yetersiz** | önsel yok |  | - |
| 11746 | 23 / 480* | 266 B | 1028 | KAĞITHANE | 88 | ana yol | 23 / 9 | 0.49 / 0.89 | -0.40 (%100) | -0.40 (%91) | dönüş | belirsiz (ayrışma zayıf) | **dönüş** | önsel yok |  | 83 |
| 3916 | 648* / 28 | 357 K | 270 | KAĞITHANE | 17 | yan yol/rampa? (düşük serbest akış) | 1 / 0 | 0.08 / -0.05 | +0.13 (%100) | +0.05 (%100) | veri yetersiz | veri yetersiz | **veri yetersiz** | önsel yok |  | 15 |
| 3858 | 32 / 584* | 264 B | 310 | KAĞITHANE | 49 | yan yol/rampa? (düşük serbest akış) | 23 / 9 | 0.37 / 0.76 | -0.36 (%100) | -0.28 (%91) | dönüş | belirsiz (profile benzemiyor) | **dönüş** | önsel yok |  | 49 |
| 13917 | 272* / 36 | 122 GD | 835 | KAĞITHANE | 24 | yan yol/rampa? (düşük serbest akış) | 16 / 1 | 0.16 / 0.06 | +0.12 (%81) | +0.24 (%100) | belirsiz (profile benzemiyor) | veri yetersiz | **belirsiz (profile benzemiyor)** | önsel yok |  | 16 |
| 3917 | 265* / 41 | 306 KB | 855 | KAĞITHANE | 22 | yan yol/rampa? (düşük serbest akış) | 21 / 4 | 0.36 / 0.26 | +0.00 (%52) | - (-) | belirsiz (profile benzemiyor) | belirsiz (profile benzemiyor) | **belirsiz (profile benzemiyor)** | önsel yok |  | 20 |
| 7618 | 46 / 732* | 11 K | 326 | KAĞITHANE | 39 | yan yol/rampa? (düşük serbest akış) | 23 / 9 | 0.52 / 0.73 | -0.18 (%96) | -0.20 (%83) | dönüş | belirsiz (profile benzemiyor) | **dönüş** | önsel yok |  | 35 |
| 3860 | 73 / 672* | 207 GB | 520 | KAĞITHANE | 40 | yan yol/rampa? (düşük serbest akış) | 23 / 9 | 0.53 / 0.55 | -0.03 (%57) | -0.06 (%70) | belirsiz (ayrışma zayıf) | belirsiz (profile benzemiyor) | **belirsiz (ayrışma zayıf)** | önsel yok |  | 36 |
| 7616 | 88 / 712* | 224 GB | 349 | KAĞITHANE | 46 | yan yol/rampa? (düşük serbest akış) | 18 / 8 | 0.26 / 0.31 | -0.04 (%61) | -0.11 (%88) | belirsiz (profile benzemiyor) | belirsiz (profile benzemiyor) | **belirsiz (profile benzemiyor)** | önsel yok |  | 35 |
| 2185 | 104 / 866* | 92 D | 620 | ŞİŞLİ | 48 | yan yol/rampa? (düşük serbest akış) | 23 / 9 | 0.64 / 0.66 | -0.02 (%52) | +0.20 (%57) | belirsiz (ayrışma zayıf) | gidiş? (tek ölçüt) | **gidiş? (yalnız hafta sonu)** | önsel yok |  | 47 |
| 3863 | 108 / 563* | 60 KD | 284 | KAĞITHANE | 26 | yan yol/rampa? (düşük serbest akış) | 22 / 9 | 0.61 / 0.55 | +0.09 (%73) | +0.15 (%71) | belirsiz (ayrışma zayıf) | belirsiz (profile benzemiyor) | **belirsiz (ayrışma zayıf)** | önsel yok |  | 16 |
| 201 | 111 / 865* | 205 GB | 444 | ŞİŞLİ | 64 | yan yol/rampa? (düşük serbest akış) | 23 / 9 | 0.71 / 0.52 | +0.18 (%96) | -0.13 (%57) | gidiş? (tek ölçüt) | dönüş? (tek ölçüt) | **belirsiz (hafta içi / sonu çelişiyor)** | önsel yok |  | 56 |
| 13863 | 112 / 562* | 240 GB | 284 | KAĞITHANE | 27 | yan yol/rampa? (düşük serbest akış) | 22 / 7 | 0.38 / 0.51 | -0.16 (%82) | +0.19 (%83) | dönüş? (tek ölçüt) | belirsiz (profile benzemiyor) | **dönüş? (tek ölçüt)** | önsel yok |  | 16 |
| 11083 | 115 / 840* | 277 B | 1051 | ŞİŞLİ | 44 | yan yol/rampa? (düşük serbest akış) | 20 / 8 | -0.06 / -0.03 | -0.04 (%70) | -0.19 (%61) | belirsiz (profile benzemiyor) | belirsiz (profile benzemiyor) | **belirsiz (profile benzemiyor)** | önsel yok |  | 45 |
| 3856 | 116 / 859* | 274 B | 496 | ŞİŞLİ | 59 | yan yol/rampa? (düşük serbest akış) | 23 / 9 | 0.43 / 0.84 | -0.40 (%100) | -0.40 (%96) | dönüş | dönüş? (tek ölçüt) | **dönüş** | önsel yok |  | 58 |
| 7617 | 121 / 829* | 181 G | 179 | KAĞITHANE | 52 | yan yol/rampa? (düşük serbest akış) | 23 / 9 | 0.27 / 0.29 | +0.03 (%61) | +0.03 (%61) | belirsiz (profile benzemiyor) | belirsiz (profile benzemiyor) | **belirsiz (profile benzemiyor)** | önsel yok |  | 53 |
| 10201 | 124 / 877* | 25 KD | 462 | ŞİŞLİ | 68 | ana yol | 23 / 9 | 0.65 / 0.42 | +0.27 (%83) | -0.04 (%57) | gidiş? (tek ölçüt) | belirsiz (profile benzemiyor) | **gidiş? (tek ölçüt)** | önsel yok |  | 60 |
| 7610 | 126 / 889* | 257 B | 267 | ŞİŞLİ | 36 | yan yol/rampa? (düşük serbest akış) | 23 / 9 | 0.36 / 0.40 | -0.03 (%61) | +0.03 (%57) | belirsiz (profile benzemiyor) | belirsiz (profile benzemiyor) | **belirsiz (profile benzemiyor)** | önsel yok |  | 37 |
| 1083 | 129 / 854* | 99 D | 1012 | ŞİŞLİ | 37 | yan yol/rampa? (düşük serbest akış) | 23 / 9 | 0.47 / 0.53 | -0.06 (%52) | +0.09 (%70) | belirsiz (ayrışma zayıf) | gidiş | **gidiş? (yalnız hafta sonu)** | önsel yok |  | 26 |
| 7609 | 135 / 894* | 111 D | 112 | ŞİŞLİ | 30 | yan yol/rampa? (kısa, düşük serbest akış) | 23 / 9 | 0.19 / 0.09 | +0.10 (%87) | -0.10 (%67) | belirsiz (profile benzemiyor) | belirsiz (profile benzemiyor) | **belirsiz (profile benzemiyor)** | önsel yok |  | 38 |
| 13925 | 139 / 573* | 154 GD | 755 | KAĞITHANE | 23 | yan yol/rampa? (düşük serbest akış) | 3 / 0 | 0.11 / 0.13 | -0.02 (%67) | -0.11 (%100) | veri yetersiz | veri yetersiz | **veri yetersiz** | önsel yok |  | 19 |
| 3925 | 139 / 578* | 336 KB | 744 | KAĞITHANE | - | ana yol | 3 / 0 | 0.08 / 0.03 | +0.05 (%67) | - (-) | veri yetersiz | veri yetersiz | **veri yetersiz** | önsel yok |  | 17 |
| 3918 | 147 / 424* | 336 KB | 931 | KAĞITHANE | 26 | yan yol/rampa? (düşük serbest akış) | 23 / 9 | 0.56 / 0.51 | +0.07 (%70) | +0.14 (%81) | gidiş? (tek ölçüt) | belirsiz (profile benzemiyor) | **gidiş? (tek ölçüt)** | önsel yok |  | 18 |
| 3921 | 160 / 749* | 4 K | 222 | KAĞITHANE | 24 | yan yol/rampa? (düşük serbest akış) | 23 / 9 | 0.59 / 0.27 | +0.37 (%100) | +0.33 (%91) | gidiş | belirsiz (profile benzemiyor) | **gidiş** | önsel yok |  | 12 |
| 3924 | 160 / 699* | 4 K | 253 | KAĞITHANE | 23 | yan yol/rampa? (düşük serbest akış) | 21 / 5 | 0.57 / 0.38 | +0.20 (%90) | +0.28 (%100) | gidiş? (tek ölçüt) | belirsiz (profile benzemiyor) | **gidiş? (tek ölçüt)** | önsel yok |  | 14 |
| 13924 | 160 / 692* | 164 G | 180 | KAĞITHANE | - | ana yol | 0 / 0 | - / - | - (-) | - (-) | veri yetersiz | veri yetersiz | **veri yetersiz** | önsel yok |  | - |
| 12187 | 161 / 646* | 296 KB | 265 | ŞİŞLİ | 30 | yan yol/rampa? (düşük serbest akış) | 23 / 9 | 0.49 / 0.64 | -0.15 (%74) | -0.25 (%70) | dönüş? (tek ölçüt) | belirsiz (profile benzemiyor) | **dönüş? (tek ölçüt)** | önsel yok |  | 21 |
| 2187 | 167 / 664* | 113 GD | 249 | ŞİŞLİ | 30 | yan yol/rampa? (düşük serbest akış) | 23 / 9 | 0.65 / 0.47 | +0.17 (%91) | +0.02 (%57) | gidiş? (tek ölçüt) | belirsiz (profile benzemiyor) | **gidiş? (tek ölçüt)** | önsel yok |  | 26 |
| 3855 | 179 / 854* | 326 KB | 197 | ŞİŞLİ | 44 | yan yol/rampa? (düşük serbest akış) | 23 / 9 | 0.60 / 0.50 | +0.09 (%70) | +0.32 (%91) | gidiş? (tek ölçüt) | belirsiz (profile benzemiyor) | **gidiş? (tek ölçüt)** | önsel yok |  | 32 |
| 2220 | 195 / 567* | 348 K | 79 | ŞİŞLİ | 22 | yan yol/rampa? (kısa, düşük serbest akış) | 22 / 9 | 0.64 / 0.65 | +0.02 (%59) | -0.03 (%75) | belirsiz (ayrışma zayıf) | belirsiz (profile benzemiyor) | **belirsiz (ayrışma zayıf)** | önsel yok |  | 10 |
| 2217 | 196 / 525* | 230 GB | 422 | ŞİŞLİ | 26 | yan yol/rampa? (düşük serbest akış) | 23 / 9 | 0.69 / 0.36 | +0.33 (%100) | +0.39 (%100) | gidiş | gidiş | **gidiş** | önsel yok |  | 13 |
| 2219 | 196 / 619* | 10 K | 78 | ŞİŞLİ | 24 | yan yol/rampa? (kısa, düşük serbest akış) | 23 / 9 | 0.71 / 0.64 | +0.10 (%70) | +0.20 (%59) | belirsiz (ayrışma zayıf) | gidiş | **gidiş? (yalnız hafta sonu)** | önsel yok |  | 9 |
| 12220 | 196 / 562* | 163 G | 80 | ŞİŞLİ | 15 | yan yol/rampa? (kısa, düşük serbest akış) | 21 / 6 | 0.38 / 0.22 | +0.14 (%71) | - (-) | belirsiz (profile benzemiyor) | belirsiz (profile benzemiyor) | **belirsiz (profile benzemiyor)** | önsel yok |  | 5 |

</details>

<details><summary>KUMKAPI / KUMKAPI_DONUS — 6 aday (iki noktanın ±200 m'si)</summary>

- profil (hafta içi medyan): gidiş: gece 62, akşam/gece 0.85, sabah/gece 0.89; dönüş: gece 58, akşam/gece 1.00, sabah/gece 1.01

| segment | uzaklık 0011 / 0010 (m) | açı (°) | uzunluk (m) | ilçe | serbest akış | yol | gün h.içi / h.sonu | h.içi r gidiş / dönüş | h.içi Δr medyan (tutarlılık) | h.içi oran payı medyan (tutarlılık) | hafta içi | hafta sonu | şekil kararı | geometri | uyum | son hız |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 12095 | 7 / 231* | 279 B | 972 | FATİH | 67 | ana yol | 21 / 9 | -0.09 / -0.10 | -0.03 (%52) | -0.13 (%86) | belirsiz (profile benzemiyor) | belirsiz (profile benzemiyor) | **belirsiz (profile benzemiyor)** | önsel yok |  | 65 |
| 2091 | 12 / 248* | 281 B | 510 | FATİH | 54 | ana yol | 23 / 9 | 0.48 / 0.19 | +0.28 (%100) | +0.26 (%100) | belirsiz (profile benzemiyor) | belirsiz (profile benzemiyor) | **belirsiz (profile benzemiyor)** | önsel yok |  | 44 |
| 2095 | 25 / 214* | 99 D | 967 | FATİH | 52 | ana yol | 22 / 9 | 0.55 / 0.02 | +0.57 (%100) | +0.20 (%100) | gidiş | dönüş? (tek ölçüt) | **belirsiz (hafta içi / sonu çelişiyor)** | önsel yok |  | 52 |
| 2090 | 49 / 189 | 99 D | 519 | FATİH | 57 | ana yol | 23 / 9 | 0.29 / 0.07 | +0.23 (%96) | +0.18 (%95) | belirsiz (profile benzemiyor) | belirsiz (profile benzemiyor) | **belirsiz (profile benzemiyor)** | önsel yok |  | 53 |
| 12096 | 192 / 255* | 269 B | 988 | FATİH | 60 | ana yol | 21 / 9 | 0.42 / 0.08 | +0.29 (%100) | +0.12 (%100) | belirsiz (profile benzemiyor) | dönüş? (tek ölçüt) | **dönüş? (yalnız hafta sonu)** | önsel yok |  | 59 |
| 2096 | 193 / 244* | 89 D | 995 | FATİH | 62 | ana yol | 21 / 9 | 0.51 / 0.15 | +0.38 (%100) | -0.04 (%76) | gidiş? (tek ölçüt) | dönüş? (tek ölçüt) | **belirsiz (hafta içi / sonu çelişiyor)** | önsel yok |  | 60 |

</details>

<details><summary>D100_KOZYATAGI / D100_KOZYATAGI_DONUS — 25 aday (iki noktanın ±200 m'si)</summary>

- profil (hafta içi medyan): gidiş: gece 92, akşam/gece 0.17, sabah/gece 0.70; dönüş: gece 83, akşam/gece 0.54, sabah/gece 0.60

| segment | uzaklık 0011 / 0010 (m) | açı (°) | uzunluk (m) | ilçe | serbest akış | yol | gün h.içi / h.sonu | h.içi r gidiş / dönüş | h.içi Δr medyan (tutarlılık) | h.içi oran payı medyan (tutarlılık) | hafta içi | hafta sonu | şekil kararı | geometri | uyum | son hız |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 6101 | 575* / 1 | 23 KD | 571 | ATAŞEHİR | 39 | yan yol/rampa? (düşük serbest akış) | 23 / 9 | 0.71 / 0.84 | -0.13 (%96) | -0.01 (%52) | belirsiz (ayrışma zayıf) | belirsiz (ayrışma zayıf) | **belirsiz (ayrışma zayıf)** | dönüş yönü |  | 25 |
| 314 | 5 / 663* | 154 GD | 996 | ATAŞEHİR | 92 | ana yol | 23 / 9 | 0.94 / 0.72 | +0.22 (%100) | +0.33 (%100) | gidiş | belirsiz (ayrışma zayıf) | **gidiş** | gidiş yönü | ✓ | 67 |
| 10314 | 10 / 647* | 334 KB | 977 | ATAŞEHİR | 86 | ana yol | 23 / 9 | 0.65 / 0.94 | -0.28 (%100) | -0.00 (%57) | dönüş? (tek ölçüt) | dönüş? (tek ölçüt) | **dönüş? (tek ölçüt)** | dönüş yönü | ✓ | 46 |
| 16101 | 557* / 11 | 205 GB | 539 | ATAŞEHİR | 40 | yan yol/rampa? (düşük serbest akış) | 23 / 9 | 0.85 / 0.80 | +0.04 (%65) | +0.14 (%91) | gidiş? (tek ölçüt) | belirsiz (ayrışma zayıf) | **gidiş? (tek ölçüt)** | gidiş yönü | ✓ | 21 |
| 3166 | 15 / 299* | 33 KD | 1070 | ATAŞEHİR | 68 | yan yol/rampa? (düşük serbest akış) | 23 / 9 | 0.65 / 0.61 | +0.03 (%52) | +0.13 (%78) | gidiş? (tek ölçüt) | gidiş? (tek ölçüt) | **gidiş? (tek ölçüt)** | dönüş yönü | ⚠ çelişki | 68 |
| 3165 | 24 / 373* | 209 GB | 1502 | ATAŞEHİR | 76 | ana yol | 23 / 9 | 0.82 / 0.52 | +0.32 (%100) | +0.46 (%100) | gidiş | gidiş? (tek ölçüt) | **gidiş** | gidiş yönü | ✓ | 20 |
| 11980 | 41 / 161 | 218 GB | 1061 | ATAŞEHİR | 36 | yan yol/rampa? (dik/yan yön, düşük serbest akış) | 23 / 8 | 0.55 / 0.51 | +0.04 (%61) | -0.04 (%61) | belirsiz (ayrışma zayıf) | belirsiz (profile benzemiyor) | **belirsiz (ayrışma zayıf)** | yan/dik yol |  | 22 |
| 1980 | 48 / 165 | 37 KD | 1078 | ATAŞEHİR | 39 | yan yol/rampa? (dik/yan yön, düşük serbest akış) | 23 / 9 | 0.71 / 0.73 | -0.02 (%61) | -0.29 (%96) | dönüş? (tek ölçüt) | belirsiz (ayrışma zayıf) | **dönüş? (tek ölçüt)** | yan/dik yol |  | 23 |
| 13163 | 66 / 707* | 291 B | 954 | KADIKÖY | 37 | yan yol/rampa? (düşük serbest akış) | 23 / 9 | 0.62 / 0.79 | -0.17 (%100) | -0.38 (%100) | dönüş | belirsiz (ayrışma zayıf) | **dönüş** | dönüş yönü | ✓ | 22 |
| 7683 | 68 / 698* | 164 G | 349 | KADIKÖY | 48 | yan yol/rampa? (düşük serbest akış) | 23 / 9 | 0.73 / 0.69 | +0.03 (%61) | -0.14 (%57) | belirsiz (ayrışma zayıf) | belirsiz (profile benzemiyor) | **belirsiz (ayrışma zayıf)** | gidiş yönü |  | 29 |
| 3163 | 72 / 713* | 108 D | 953 | KADIKÖY | 32 | yan yol/rampa? (düşük serbest akış) | 23 / 9 | 0.51 / 0.63 | -0.11 (%96) | -0.28 (%100) | dönüş? (tek ölçüt) | belirsiz (profile benzemiyor) | **dönüş? (tek ölçüt)** | gidiş yönü | ⚠ çelişki | 27 |
| 6928 | 81 / 707* | 207 GB | 454 | KADIKÖY | 33 | yan yol/rampa? (düşük serbest akış) | 22 / 8 | 0.66 / 0.77 | -0.10 (%82) | -0.25 (%90) | dönüş? (tek ölçüt) | belirsiz (ayrışma zayıf) | **dönüş? (tek ölçüt)** | gidiş yönü | ⚠ çelişki | 19 |
| 13131 | 81 / 707* | 336 KB | 847 | KADIKÖY | 41 | yan yol/rampa? (düşük serbest akış) | 22 / 9 | 0.66 / 0.77 | -0.11 (%86) | -0.16 (%71) | belirsiz (ayrışma zayıf) | belirsiz (profile benzemiyor) | **belirsiz (ayrışma zayıf)** | dönüş yönü |  | 25 |
| 16928 | 84 / 707* | 26 KD | 455 | KADIKÖY | 28 | yan yol/rampa? (düşük serbest akış) | 15 / 2 | 0.39 / 0.52 | -0.12 (%87) | -0.35 (%100) | belirsiz (ayrışma zayıf) | veri yetersiz | **belirsiz (ayrışma zayıf)** | dönüş yönü |  | 17 |
| 3131 | 85 / 713* | 156 GD | 849 | KADIKÖY | 50 | yan yol/rampa? (düşük serbest akış) | 23 / 9 | 0.72 / 0.80 | -0.08 (%100) | +0.14 (%83) | gidiş? (tek ölçüt) | belirsiz (ayrışma zayıf) | **gidiş? (tek ölçüt)** | gidiş yönü | ✓ | 26 |
| 3169 | 110 / 649* | 325 KB | 661 | ATAŞEHİR | 61 | yan yol/rampa? (düşük serbest akış) | 23 / 9 | 0.64 / 0.76 | -0.15 (%91) | -0.25 (%91) | dönüş? (tek ölçüt) | belirsiz (ölçütler çelişiyor) | **dönüş? (tek ölçüt)** | dönüş yönü | ✓ | 49 |
| 6102 | 738* / 121 | 352 K | 313 | ATAŞEHİR | - | ana yol | 0 / 0 | - / - | - (-) | - (-) | veri yetersiz | veri yetersiz | **veri yetersiz** | dönüş yönü |  | - |
| 11981 | 500* / 123 | 279 B | 987 | ATAŞEHİR | 46 | yan yol/rampa? (düşük serbest akış) | 23 / 9 | 0.63 / 0.86 | -0.22 (%100) | -0.24 (%87) | dönüş | dönüş? (tek ölçüt) | **dönüş** | dönüş yönü | ✓ | 25 |
| 6103 | 769* / 124 | 91 D | 770 | ATAŞEHİR | 37 | yan yol/rampa? (dik/yan yön, düşük serbest akış) | 22 / 9 | 0.61 / 0.79 | -0.13 (%100) | -0.05 (%76) | belirsiz (ayrışma zayıf) | belirsiz (profile benzemiyor) | **belirsiz (ayrışma zayıf)** | yan/dik yol |  | 21 |
| 6172 | 133 / 681* | 308 KB | 291 | ATAŞEHİR | 36 | yan yol/rampa? (düşük serbest akış) | 23 / 9 | 0.68 / 0.91 | -0.19 (%100) | +0.25 (%100) | belirsiz (ölçütler çelişiyor) | dönüş? (tek ölçüt) | **dönüş? (yalnız hafta sonu)** | dönüş yönü | ✓ | 7 |
| 16168 | 457* / 135 | 201 G | 510 | ATAŞEHİR | 26 | yan yol/rampa? (düşük serbest akış) | 23 / 9 | 0.60 / 0.20 | +0.38 (%100) | +0.18 (%83) | gidiş | belirsiz (ayrışma zayıf) | **gidiş** | gidiş yönü | ✓ | 21 |
| 1981 | 497* / 136 | 98 D | 974 | ATAŞEHİR | 46 | yan yol/rampa? (düşük serbest akış) | 23 / 9 | 0.75 / 0.88 | -0.13 (%100) | -0.28 (%96) | dönüş? (tek ölçüt) | dönüş? (tek ölçüt) | **dönüş? (tek ölçüt)** | gidiş yönü | ⚠ çelişki | 26 |
| 6168 | 477* / 161 | 24 KD | 509 | ATAŞEHİR | 26 | yan yol/rampa? (düşük serbest akış) | 23 / 4 | 0.01 / -0.18 | +0.20 (%100) | -0.26 (%100) | belirsiz (profile benzemiyor) | belirsiz (profile benzemiyor) | **belirsiz (profile benzemiyor)** | dönüş yönü |  | 30 |
| 16103 | 810* / 170 | 274 B | 747 | ATAŞEHİR | 36 | yan yol/rampa? (dik/yan yön, düşük serbest akış) | 22 / 9 | 0.50 / 0.77 | -0.23 (%100) | +0.15 (%86) | belirsiz (ölçütler çelişiyor) | belirsiz (ayrışma zayıf) | **belirsiz (ölçütler çelişiyor)** | yan/dik yol |  | 17 |
| 3168 | 192 / 680* | 140 GD | 839 | KADIKÖY | 56 | yan yol/rampa? (düşük serbest akış) | 23 / 9 | 0.89 / 0.84 | +0.05 (%78) | +0.23 (%100) | gidiş? (tek ölçüt) | belirsiz (ayrışma zayıf) | **gidiş? (tek ölçüt)** | gidiş yönü | ✓ | 30 |

</details>

<details><summary>D100_KARTAL / D100_KARTAL_DONUS — 22 aday (iki noktanın ±200 m'si)</summary>

- profil (hafta içi medyan): gidiş: gece 92, akşam/gece 0.60, sabah/gece 0.81; dönüş: gece 85, akşam/gece 0.65, sabah/gece 0.64

| segment | uzaklık 0011 / 0010 (m) | açı (°) | uzunluk (m) | ilçe | serbest akış | yol | gün h.içi / h.sonu | h.içi r gidiş / dönüş | h.içi Δr medyan (tutarlılık) | h.içi oran payı medyan (tutarlılık) | hafta içi | hafta sonu | şekil kararı | geometri | uyum | son hız |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 325 | 0 / 499* | 112 D | 998 | KARTAL | 87 | ana yol | 23 / 9 | 0.73 / 0.76 | -0.00 (%52) | +0.11 (%87) | gidiş? (tek ölçüt) | gidiş? (tek ölçüt) | **gidiş? (tek ölçüt)** | gidiş yönü | ✓ | 76 |
| 10325 | 14 / 513* | 292 B | 995 | KARTAL | 98 | ana yol | 23 / 9 | 0.54 / 0.62 | -0.10 (%74) | -0.11 (%78) | dönüş? (tek ölçüt) | dönüş? (tek ölçüt) | **dönüş? (tek ölçüt)** | dönüş yönü | ✓ | 95 |
| 6076 | 16 / 554* | 112 D | 767 | KARTAL | 55 | yan yol/rampa? (düşük serbest akış) | 23 / 9 | 0.73 / 0.72 | -0.00 (%52) | +0.12 (%87) | gidiş? (tek ölçüt) | gidiş? (tek ölçüt) | **gidiş? (tek ölçüt)** | gidiş yönü | ✓ | 45 |
| 7872 | 18 / 599* | 69 D | 166 | KARTAL | 33 | yan yol/rampa? (düşük serbest akış) | 23 / 9 | 0.42 / 0.49 | -0.10 (%83) | +0.09 (%83) | belirsiz (profile benzemiyor) | belirsiz (profile benzemiyor) | **belirsiz (profile benzemiyor)** | gidiş yönü |  | 31 |
| 6077 | 31 / 614* | 292 B | 749 | KARTAL | 57 | yan yol/rampa? (düşük serbest akış) | 23 / 9 | 0.63 / 0.74 | -0.13 (%96) | -0.10 (%100) | dönüş? (tek ölçüt) | dönüş? (tek ölçüt) | **dönüş? (tek ölçüt)** | dönüş yönü | ✓ | 46 |
| 7874 | 38 / 634* | 353 K | 156 | KARTAL | 38 | yan yol/rampa? (dik/yan yön, düşük serbest akış) | 14 / 2 | 0.39 / 0.36 | +0.07 (%79) | +0.02 (%100) | belirsiz (profile benzemiyor) | veri yetersiz | **belirsiz (profile benzemiyor)** | yan/dik yol |  | 40 |
| 16393 | 46 / 138 | 184 G | 655 | KARTAL | 28 | yan yol/rampa? (dik/yan yön, düşük serbest akış) | 23 / 9 | 0.68 / 0.66 | +0.02 (%65) | -0.03 (%59) | belirsiz (ayrışma zayıf) | belirsiz (profile benzemiyor) | **belirsiz (ayrışma zayıf)** | yan/dik yol |  | 19 |
| 6362 | 75 / 530* | 292 B | 845 | KARTAL | 57 | yan yol/rampa? (düşük serbest akış) | 23 / 9 | 0.35 / 0.53 | -0.18 (%91) | -0.15 (%96) | dönüş | dönüş? (tek ölçüt) | **dönüş** | dönüş yönü | ✓ | 56 |
| 16403 | 646* / 89 | 290 B | 485 | KARTAL | 29 | yan yol/rampa? (düşük serbest akış) | 22 / 9 | 0.40 / 0.43 | -0.03 (%73) | -0.02 (%60) | belirsiz (profile benzemiyor) | belirsiz (profile benzemiyor) | **belirsiz (profile benzemiyor)** | dönüş yönü |  | 25 |
| 6393 | 89 / 131 | 7 K | 639 | KARTAL | 28 | yan yol/rampa? (dik/yan yön, düşük serbest akış) | 22 / 9 | 0.45 / 0.52 | -0.08 (%95) | -0.09 (%75) | belirsiz (ayrışma zayıf) | belirsiz (profile benzemiyor) | **belirsiz (ayrışma zayıf)** | yan/dik yol |  | 22 |
| 817 | 97 / 594* | 56 KD | 959 | KARTAL | 52 | yan yol/rampa? (düşük serbest akış) | 23 / 9 | 0.77 / 0.69 | +0.03 (%70) | +0.10 (%96) | gidiş? (tek ölçüt) | gidiş? (tek ölçüt) | **gidiş? (tek ölçüt)** | gidiş yönü | ✓ | 44 |
| 6403 | 664* / 98 | 109 D | 487 | KARTAL | 27 | yan yol/rampa? (düşük serbest akış) | 22 / 9 | 0.23 / 0.30 | -0.10 (%86) | -0.04 (%100) | belirsiz (profile benzemiyor) | belirsiz (profile benzemiyor) | **belirsiz (profile benzemiyor)** | gidiş yönü |  | 21 |
| 7131 | 101 / 711* | 22 K | 553 | KARTAL | 40 | yan yol/rampa? (dik/yan yön, düşük serbest akış) | 23 / 9 | 0.83 / 0.82 | +0.02 (%70) | -0.11 (%83) | dönüş? (tek ölçüt) | dönüş? (tek ölçüt) | **dönüş? (tek ölçüt)** | yan/dik yol |  | 31 |
| 6363 | 102 / 484* | 112 D | 883 | KARTAL | 58 | yan yol/rampa? (düşük serbest akış) | 23 / 9 | 0.72 / 0.59 | +0.13 (%87) | +0.15 (%100) | gidiş? (tek ölçüt) | belirsiz (profile benzemiyor) | **gidiş? (tek ölçüt)** | gidiş yönü | ✓ | 44 |
| 10817 | 108 / 609* | 236 GB | 920 | KARTAL | 52 | yan yol/rampa? (düşük serbest akış) | 23 / 9 | 0.76 / 0.80 | -0.05 (%87) | -0.02 (%61) | belirsiz (ayrışma zayıf) | gidiş? (tek ölçüt) | **gidiş? (yalnız hafta sonu)** | dönüş yönü | ⚠ çelişki | 40 |
| 17131 | 111 / 717* | 202 G | 556 | KARTAL | 40 | yan yol/rampa? (dik/yan yön, düşük serbest akış) | 23 / 9 | 0.66 / 0.80 | -0.13 (%100) | -0.16 (%100) | dönüş? (tek ölçüt) | belirsiz (ayrışma zayıf) | **dönüş? (tek ölçüt)** | yan/dik yol |  | 29 |
| 7875 | 150 / 775* | 260 B | 230 | KARTAL | 43 | yan yol/rampa? (düşük serbest akış) | 21 / 8 | 0.25 / 0.28 | -0.05 (%76) | -0.01 (%50) | belirsiz (profile benzemiyor) | belirsiz (profile benzemiyor) | **belirsiz (profile benzemiyor)** | dönüş yönü |  | 38 |
| 6402 | 667* / 164 | 358 K | 667 | KARTAL | 26 | yan yol/rampa? (dik/yan yön, düşük serbest akış) | 22 / 9 | 0.52 / 0.58 | -0.02 (%73) | -0.07 (%69) | belirsiz (ayrışma zayıf) | belirsiz (profile benzemiyor) | **belirsiz (ayrışma zayıf)** | yan/dik yol |  | 19 |
| 7873 | 169 / 616* | 164 G | 174 | KARTAL | 42 | yan yol/rampa? (düşük serbest akış) | 23 / 9 | 0.34 / 0.39 | -0.08 (%91) | +0.09 (%68) | belirsiz (profile benzemiyor) | belirsiz (profile benzemiyor) | **belirsiz (profile benzemiyor)** | gidiş yönü |  | 40 |
| 16392 | 651* / 174 | 269 B | 325 | KARTAL | 31 | yan yol/rampa? (düşük serbest akış) | 22 / 9 | 0.69 / 0.75 | -0.03 (%82) | -0.08 (%71) | belirsiz (ayrışma zayıf) | gidiş? (tek ölçüt) | **gidiş? (yalnız hafta sonu)** | dönüş yönü | ⚠ çelişki | 21 |
| 6392 | 664* / 184 | 87 D | 318 | KARTAL | 32 | yan yol/rampa? (düşük serbest akış) | 22 / 9 | 0.56 / 0.70 | -0.12 (%95) | -0.16 (%100) | belirsiz (ayrışma zayıf) | belirsiz (profile benzemiyor) | **belirsiz (ayrışma zayıf)** | gidiş yönü |  | 19 |
| 16402 | 664* / 184 | 177 G | 681 | KARTAL | 28 | yan yol/rampa? (dik/yan yön, düşük serbest akış) | 22 / 9 | 0.53 / 0.59 | -0.06 (%91) | -0.11 (%75) | dönüş? (tek ölçüt) | belirsiz (profile benzemiyor) | **dönüş? (tek ölçüt)** | yan/dik yol |  | 19 |

</details>

- **Plandan sapmalar ve nedenleri:**
  1. **0011'in SQL'i de sabitlendi.** Reviewer notu yalnız 0017'yi söylüyordu, ama 0011 de
     `location_alignment`'tan import ediyordu; aynı risk. SQL birebir aynı.
  2. **Migration'larda `src` importu testle yasaklandı.** Kural ileride de korunsun diye.
  3. **Plan 3.2'deki "son 24 saatlik ortalama hız" yerine 33 günlük, gün gün şekil karşılaştırması
     yapıldı.** Reviewer notları ve B2 kararı bunu gerektirdi.
     - Önce canlı uçtan 10 dk'lık anlık görüntü toplandı. Tek akşamlık veri yöntemi doğrulamadı
       (472 ters çıktı).
     - Toplama durduruldu; veri B2 arşivinden alındı.
  4. **15 Temmuz için de aday değerlendirmesi yapıldı** (443 / 10443 / 442 / 10442). İstenen
     çelişki yorumu, köprü üstü segmentlerle yapılamıyordu.
  5. **Analiz betikleri repoya girmedi.** Tek seferlik oldukları için scratchpad'de kaldılar;
     istenirse `src/scripts/` altına alınabilir. Tablolar bu rapordadır.
  6. **`ingest-b2` CLI'ına `--memory-limit` bayrağı** kullanıcı notuyla Faz 4a'ya kondu
     (`faz-4a-arsiv-kurtarma` branch'i). Bin deposu o koddan üretildi.
- **Yeni env değişkenleri:** yok. **Migration'lar:** yok (0018 adım 2'de).
- **Test çıktısı:**
  ```
  $ pytest tests/unit -q
  204 passed, 1 warning in 9.28s
  $ ruff check --select F,E9,B <değişen 7 dosya>
  All checks passed!
  ```
  Entegrasyon testleri bu adımda koşulmadı: Mac'te swap 21,5 GB'ın 20,7 GB'ı dolu, dev
  container'ları kapalıydı. Bu adımda değişen tek davranışsal kod, migration SQL'inin sabitlenmesi;
  dev'de downgrade → migrate denemesiyle doğrulandı. Adım 2'de tam koşulacak.
- **Canlıya alırken yapılacak tek seferlik işler:**
  1. **Bin deposunu Pi'ye kopyala:** `docs/ops.md` → "Bin deposunu Pi dışında üretip kopyalama"
     (scp + `docker cp`). Bundan sonra `backfill_location_measurements` 2026-11-14 → 2026-12-16
     günlerini depodan okur; bu günler için B2'den indirme denemez.
  2. Eşleme seçimi (yukarıdaki özet tablo), adım 2'nin girdisi.
- **Açık kalan riskler:**
  1. **Kartal ve Kumkapı zayıf.** Kartal'da iki yönün profili neredeyse aynı şekilde; Kumkapı'da
     dönüş profili düz. Bu iki lokasyonda seçim büyük ölçüde geometriye ve haritaya dayanacak.
  2. **Dedektör konumu bilinmiyor.** 15 Temmuz örneği, aynı yönde bile darboğazın hangi tarafının
     seçildiğinin şekli değiştirdiğini gösteriyor.
  3. **Faz 5'ten sonra yön etiketinin etkisi azalır.** Modeller TKM verisiyle yeniden eğitilince
     her lokasyon kendi segmentlerinin verisini öğrenir. Yanlış etiket o zaman yalnız gösterimi
     etkiler. Faz 5'e kadar yanlış eşleme, modele yanlış yönün lag'ini verir.

#### Faz 3b — Adım 2: eşlemeler (0019), 15 Temmuz geçmişi, eşleme koruması (3.3)
- **Rebase:** `faz-3b-esleme`, Faz 4a merge'ü sonrası `main` @ `27607de`'ye rebase edildi.
  Çakışmalar kullanıcının talimatına göre çözüldü: 4a'nın metni korundu, 3b'ninki eklendi.
  - `docs/ops.md`: iki parçada da 4a tarafı alındı. 4a, 3b'nin "Bin deposunu Pi dışında üretip
    kopyalama" bölümünü zaten güncel haliyle içeriyordu; rebase sonrası dosya `main`'dekiyle aynı.
  - Bu plan dosyası: iki taraf da tutuldu. Faz 3b raporu Faz 4a raporundan önce.
  - `CLAUDE.md`: çakışma çıkmadı.
- **İlk commit (`3cd7d9c`): TODO.md ilke 4**, 4a'nın davranışına göre güncellendi: önce vadesi
  gelmiş en yeni saat, sonra kalan bütçeyle en eskiler; başarısız saat 1, 2, 4 … 24 saat arayla
  yeniden denenir ve yeni saatleri bloklamaz.
- **Yapılanlar:**
  - **Migration 0019** (`migrations/versions/0019_location_mappings_phase_3b.py`; `src` import etmez):
    - Yeni 8 eşleme, yalnız `segment_ids IS NULL` olan satırlara yazılır:

      | Lokasyon | Gidiş | Dönüş |
      |---|---|---|
      | Çağlayan | 1746 | 11746 |
      | Kumkapı | 2095 | 12095 |
      | D100 Kozyatağı | 314 | 10314 |
      | D100 Kartal | 325 | 10325 |

    - 15 Temmuz düzeltmesi guard'lı: gidiş `[10444]` → `[442, 443]`, dönüş `[444]` → `[10443, 10442]`.
      UPDATE yalnız eski değer duruyorsa uygulanır (`WHERE segment_ids = ARRAY[...]`). FSM değişmez.
    - `segment_bearing` eşlemeli bütün satırlar için yeniden hesaplanır. SQL, 0017'deki sabit
      metnin aynısı: `segment_ids[1]`'in ilk → son koordinatı.
    - `mapping_updated_at = now()` yalnız değişen satırlarda yazılır. Downgrade aynı guard'larla
      tersini yapar.
  - **15 Temmuz geçmişini yeniden hesaplama:**
    - `location_measurements.recompute_history` (yeni) ve `src/scripts/recompute_location_history.py`
      (CLI; `--codes`, `--from/--to`, `--dry-run`, `--show-day`).
    - Kaynaklar sırasıyla `segment_traffic_15m` ve bin deposu, güncel eşlemeyle.
    - Idempotent; seed/CSV satırlarına dokunmaz (bu saatler okunurken ayıklanır, `written`'a girmez).
    - Kaynaklarda karşılığı olmayan eski satırlar silinmez, `not_recomputed` olarak raporlanır.
    - İşletim: `docs/ops.md` → "Eşleme değişince geçmişi yeniden hesaplama".
  - **3.3 eşleme koruması:**
    - `src/services/location_guard.py` (saf kararlar): kayıp segment, aday seçimi, lokasyon başına
      ya hep ya hiç plan, yön takası MAE'si.
    - `location_worker.sync_location_segments`: `guard_mappings` + `check_direction_swaps`.
      JOB_REGISTRY'nin sonuna eklendi, her gün 05:00 UTC, `max_silence` 26 sa.
    - Kayıp segment = `segment_geometry`'de yok ya da `segment_traffic_15m`'de son 24 saatte
      (`[now-24h, now)`) hızı dolu bin yok.
    - Aday: lokasyon noktasına ≤ 200 m, saklı `segment_bearing` ile ±45°, son 24 saatte canlı, en
      yakın segment. Lokasyonun zaten kullandığı segmentler aday olmaz.
    - Bütün kayıp segmentlere aday varsa:
      - guard'lı UPDATE (`WHERE segment_ids = eski`) yapılır;
      - `mapping_updated_at` güncellenir, `segment_bearing` korunur;
      - tek seferlik warning gider: `Lokasyon eşlemesi değişti: <KOD>` (eski → yeni ID, uzaklık, açı farkı).
    - Aday yoksa eşleme silinmez, `location_mapping:<KOD>` critical açılır. Sağlıklı lokasyonun
      anahtarı her koşuda resolve edilir.
    - Son 24 saatte hiç bin yoksa kontrol atlanır; bu durumu `data_stale` kapsar.
    - **Kartal/Kumkapı yön takası:** her gün, son 7 gün, 24 sa ufku. Her hedef saat için en son
      tahmin alınır ve `tkm_segment` ölçümüyle eşleştirilir. ≥ 72 saat varsa ve iki yönün de
      canlı MAE'si takaslı MAE'den kötüyse `location_swap:<GİDİŞ_KODU>` warning açılır. Yeterli
      saat varken düzelirse resolve edilir.
  - `docs/ops.md`: iki yeni alarm anahtarı, tek seferlik olay, job satırı, "Eşleme koruması" ve
    yeniden hesaplama bölümleri. `CLAUDE.md`: yeni dosyalar, 0019, Faz 3b durumu.
  - Plan: 3.2 ve 3.3 işaretlendi. 5.4'e Kartal/Kumkapı notu eklendi; yeniden eğitimden sonra
    karşılaştırmanın neye karşı yapılacağı da orada.
- **Plandan sapmalar ve nedenleri:**
  1. **Zamanlama yalnız günlük 05:00 UTC.** Plan "haftalık geometri senkronundan 30 dk sonra +
     günlük 05:00" diyordu. ARQ'da tek bir cron bu iki zamanı ifade edemiyor. İkinci bir kayıt da
     JOB_REGISTRY'ye yeni bir ad eklerdi. Geometri senkronu pazartesi 04:00'te, kontrol 1 saat
     sonra koşuyor; gecikme 30 dk yerine 60 dk. `test_location_jobs_schedule` sıralamayı doğruluyor.
  2. **Yön takası yalnız 24 sa ufkuyla bakılıyor.** 1 sa tahmini lag_1'i, yani eşlenen yönün kendi
     son ölçümünü izler. Takaslı eşlemede de ölçüme yakın kalır, takası göstermez. 24 sa
     tahmininde modelin o yön için öğrendiği gün içi şekil baskın. Pencere 7 gün; en az 72 saat
     şartı tek bir kötü günün alarm üretmesini engeller. Değerler her gün logda (`yön takası
     kontrolü — ...`).
  3. **Arama noktası lokasyonun koordinatı.** Kayıp segmentin geometrisi silinmiş olabilir, bu
     yüzden ona bakılmıyor. Açı referansı saklı `segment_bearing`; yeni segmentin açısıyla
     güncellenmez, böylece art arda yeniden eşlemelerde yön kaymaz.
  4. **Lokasyon başına ya hep ya hiç.** 15 Temmuz gibi iki segmentli bir eşlemede biri için aday
     yoksa hiçbiri değişmez, critical gider.
  5. **`not_recomputed` satırları silinmez.** Kaynakta karşılığı yoksa eski değer olduğu gibi kalır
     ve sayılır. Dev'de 0.
  6. **Kumkapı koordinatı 2091'e hizalı, eşleme 2095** (aralarında ~25 m). `location_alignment`
     değiştirilmedi; harita ve arama noktası için 25 m fark önemsiz.
- **Yeni env değişkenleri:** yok (`.env.example` değişmedi). Eşikler `location_guard.py`'de sabit
  (200 m, ±45°, 24 sa, takas 7 gün / ≥ 72 saat / 24 sa ufku).
- **Migration'lar:** 0019. Dev'de doğrulama:
  ```
  $ python -m src.scripts.migrate                      # 0018 → 0019, "Şema güncel"
  FSM_AVRUPA {472}@86.5            FSM_AVRUPA_DONUS {10472}@266.6           (değişmedi)
  D100_15TEMMUZ_AVRUPA {442,443}@128.5   D100_15TEMMUZ_AVRUPA_DONUS {10443,10442}@321.5
  D100_KARTAL {325}@112.2          D100_KARTAL_DONUS {10325}@292.3
  D100_KOZYATAGI {314}@154.2       D100_KOZYATAGI_DONUS {10314}@334.3
  KUMKAPI {2095}@99.3              KUMKAPI_DONUS {12095}@279.3
  CAGLAYAN {1746}@86.2             CAGLAYAN_DONUS {11746}@266.2
  $ alembic downgrade 0018   → eski 4 eşleme geri geldi, diğer 8 NULL
  $ alembic upgrade head; alembic stamp 0018; alembic upgrade head   → çıktı aynı (tekrar koşma güvenli)
  ```
  Her çiftte iki yönün açı farkı 180°. Entegrasyon testi farkın > 135° olduğunu kontrol ediyor.
- **15 Temmuz geçmişi: önce / sonra (dev).**
  - "Önce": 0019'dan önce, eski eşlemeyle bin deposundan backfill edildi (2026-11-14 → 12-16).
  - "Sonra": `recompute_location_history --codes D100_15TEMMUZ_AVRUPA,D100_15TEMMUZ_AVRUPA_DONUS`.
  ```
  dry-run : 33 gün, written {15m: 4, bin_store: 1558}, changed 1548, unchanged 10, added 4
  gerçek  : aynı sayılar, ortalama |Δ| 11.48 km/s, en büyük 53.88, not_recomputed 0
  2. koşu : changed 0, unchanged 1562, added 0            (idempotent; dry-run 1,7 sn, ~390 MB)

  2026-12-10 (TR)
  saat | D100_15TEMMUZ_AVRUPA eski → yeni | D100_15TEMMUZ_AVRUPA_DONUS eski → yeni
  00 | 75.8 → 80.8 | 78.9 → 83.9
  01 | 77.5 → 85.9 | 84.8 → 85.8
  02 | 79.0 → 86.4 | 84.2 → 88.4
  03 | 81.5 → 88.2 | 85.2 → 88.0
  04 | 85.0 → 87.1 | 81.5 → 89.6
  05 | 81.0 → 86.8 | 83.8 → 88.1
  06 | 47.5 → 81.4 | 79.5 → 72.2
  07 | 37.0 → 69.9 | 68.0 → 55.4
  08 | 32.2 → 65.8 | 70.2 → 53.5
  09 | 37.0 → 48.6 | 66.2 → 53.2
  10 | 41.0 → 63.6 | 68.5 → 69.2
  11 | 39.4 → 51.2 | 63.9 → 72.2
  12 | 38.2 → 49.6 | 66.5 → 72.8
  13 | 40.2 → 38.2 | 62.2 → 71.8
  14 | 40.8 → 36.9 | 62.8 → 69.5
  15 | 57.5 → 39.9 | 65.8 → 63.8
  16 | 50.8 → 37.1 | 60.5 → 66.5
  17 | 27.8 → 33.6 | 52.2 → 29.2
  18 | 25.2 → 36.8 | 61.0 → 26.4
  19 | 59.0 → 34.2 | 56.5 → 60.4
  20 | 61.8 → 35.2 | 62.8 → 68.9
  21 | 58.4 → 37.9 | 61.9 → 70.3
  22 | 58.5 → 36.8 | 61.0 → 72.1
  23 | 64.5 → 39.0 | 64.2 → 74.9
  ```
  - Eski gidiş sabah dibi (06–09) gösteriyordu; bu dönüşün imzası.
  - Yeni gidiş 13:00'ten gece yarısına kadar uzun bir yavaşlama gösteriyor. Bu, gidiş profilinin
    imzası (eğitim verisinde "akşam 40, 12–22 arası uzun").
  - Yeni dönüş sabah (07–09) ve akşam (17–18) diplerini gösteriyor; profildeki "sabah 56, akşam 49".
- **Test çıktısı:**
  ```
  $ pytest tests/unit -q
  278 passed, 1 warning in 8.12s
  $ REDIS_PORT=6380 REDIS_PASSWORD= pytest tests/integration -m integration -q
  18 passed in 6.22s
  $ ruff check --select F,E9,B src/services/location_worker.py src/services/location_guard.py \
      src/services/location_measurements.py src/services/job_manager.py \
      src/scripts/recompute_location_history.py migrations/versions/0019_location_mappings_phase_3b.py \
      tests/unit/test_location_guard.py tests/unit/test_location_worker.py \
      tests/unit/test_location_measurements.py tests/unit/test_job_heartbeat.py \
      tests/integration/test_location_measurements_integration.py
  All checks passed!
  $ python -m src.services.job_manager | tail -2      # mevcut adlar aynı; yeni ad en sonda
  recover_archive          DB'de verisi kalmamış arşivlenmemiş saatleri yerel kop…  Her saat :50
  sync_location_segments   Segmenti geometriden düşen/24 sa verisiz lokasyonu ±45…  Her gün 05:00 (pazartesi 04:00 geometri senkronundan sonra)
  ```
  - Yeni testler: `tests/unit/test_location_guard.py` (6) ve `test_location_worker.py`'de job
    sarmalayıcısı (1).
  - `test_location_measurements.py`'de recompute testleri (3) ve `test_job_heartbeat.py`'de ad
    listesi, `max_silence` ve 05:00 > 04:00 sırası.
  - Entegrasyon (4 yeni, 2 güncellenmiş):
    - 0017+0019 eşleme ve açı durumu;
    - recompute (15m + bin deposu + seed koruması + idempotent);
    - eşleme kaybı → yeniden eşleme + warning;
    - aday yok → critical, eşleme duruyor;
    - hiç veri yok → atla;
    - takas SQL'i (en son tahmin, 24 sa ufku, ≥ 72 saat → warning).
- **Kabul kriterleri kanıtı (Faz 3, 3b'ye düşenler):**
  - *12 lokasyonun hepsi saatlik `traffic_measurements` üretiyor.* Dev'de 0019'dan sonra
    `backfill_location_measurements --from 2026-11-14 --to 2026-12-16` koşuldu (bin deposu + 15m;
    ikinci koşu 0 yazdı):
    ```
    FSM_AVRUPA                   [472]              779  2026-11-14 11:00 → 2026-12-16 23:00  ort 73.0
    FSM_AVRUPA_DONUS             [10472]            779  2026-11-14 11:00 → 2026-12-16 23:00  ort 73.4
    D100_15TEMMUZ_AVRUPA         [442, 443]         781  2026-11-14 11:00 → 2026-12-16 23:00  ort 56.0
    D100_15TEMMUZ_AVRUPA_DONUS   [10443, 10442]     781  2026-11-14 11:00 → 2026-12-16 23:00  ort 64.3
    D100_KARTAL                  [325]              781  2026-11-14 11:00 → 2026-12-16 23:00  ort 78.0
    D100_KARTAL_DONUS            [10325]            781  2026-11-14 11:00 → 2026-12-16 23:00  ort 84.2
    D100_KOZYATAGI               [314]              781  2026-11-14 11:00 → 2026-12-16 23:00  ort 67.5
    D100_KOZYATAGI_DONUS         [10314]            781  2026-11-14 11:00 → 2026-12-16 23:00  ort 57.0
    KUMKAPI                      [2095]             772  2026-11-14 11:00 → 2026-12-16 21:00  ort 45.2
    KUMKAPI_DONUS                [12095]            769  2026-11-14 11:00 → 2026-12-16 21:00  ort 66.3
    CAGLAYAN                     [1746]             779  2026-11-14 11:00 → 2026-12-16 23:00  ort 56.8
    CAGLAYAN_DONUS               [11746]            781  2026-11-14 11:00 → 2026-12-16 23:00  ort 69.5
    ```
    Aralık 781 saat. Eksikler, kaynakta 2'den az bin olan saatler; en çok Kumkapı'da (9 / 12 saat).
  - *Eşleme kaybı simülasyonu (bir segment ID'yi geometriden sil) → yeniden eşleme + alarm.*
    `test_guard_remaps_lost_segment_with_warning`. Rollback edilen bir transaction içinde dev
    DB'den `segment_geometry`'deki 325 (D100_KARTAL) silinir. Lokasyon noktasından geçen üç sentetik
    segment eklenir:
    - 990100: ters yön, canlı;
    - 990101: 115°, canlı;
    - 990102: 112°, verisiz.

    Sonuç:
    - `remapped == [{"code": "D100_KARTAL", "old": [325], "new": [990101]}]`;
    - tek warning olayı `"... 325 → 990101 (0 m, açı farkı 3°)"`;
    - `segment_bearing` 112° olarak korunuyor, `mapping_updated_at` dolu;
    - ikinci koşu bir şey değiştirmiyor.

    Aday yok durumu `test_guard_without_candidate_keeps_mapping_and_fires_critical`: Kumkapı'da
    `location_mapping:KUMKAPI` critical açılıyor, `segment_ids` `[2095]` olarak kalıyor.
  - *Gerçek veriyle çalışma (dev, salt okuma, alarm göndermeyen sahte alarm yöneticisi).* Son 15m
    bin'inden 1 saat sonrasına (2026-12-16 13:00 UTC) göre:
    `guard: {"checked": 12, "remapped": [], "unresolved": []}`. 12 resolve çağrısı yapıldı, alarm
    yok. Takas kontrolünde iki çift için `n: 0`, çünkü dev'de Kartal/Kumkapı tahmini yok.
- **Canlıya alırken yapılacak tek seferlik işler:**
  1. Deploy. `migrate` servisi 0019'u koşar. `docker logs traffic_migrate` içinde 0018 → 0019 ve
     "Şema güncel" görünmeli. Sonra `/api/v1/locations/KUMKAPI` → `segment_ids: [2095]`.
  2. Bin deposunu Pi'ye kopyala (adım 1'deki iş 1; `docs/ops.md` → "Bin deposunu Pi dışında üretip
     kopyalama"). 3. ve 4. adımlar bunu bekler.
  3. 15 Temmuz geçmişini yeniden hesapla. Önce dry-run, sonra gerçek koşu:
     ```bash
     docker exec traffic_worker python -m src.scripts.recompute_location_history \
       --codes D100_15TEMMUZ_AVRUPA,D100_15TEMMUZ_AVRUPA_DONUS --dry-run --show-day 2026-12-10
     docker exec traffic_worker python -m src.scripts.recompute_location_history \
       --codes D100_15TEMMUZ_AVRUPA,D100_15TEMMUZ_AVRUPA_DONUS
     ```
     Tekrar koşunca `"changed": 0` görünmeli.
  4. Yeni 8 lokasyonun geçmişi. Son 8 günü `backfill_location_measurements` job'u kendisi
     doldurur. Daha eskisi için:
     `docker exec traffic_worker python -m src.scripts.backfill_location_measurements --from 2026-11-14`
     (B2 varsayılan kapalı; depodaki günler depodan okunur).
  5. İlk 05:00 UTC'den sonra worker logunda `sync_location_segments: {... "checked": 12 ...}` satırı
     görünmeli. Takas kontrolü, Kartal/Kumkapı için 24 sa tahmini ve ölçümün en az 72 saat birikmesini
     bekler; anlamlı ilk sonuç deploy'dan ~4 gün sonra (log satırı `yön takası kontrolü — ...`).
- **Nisan–Temmuz ingest'i (2026-04-26 → 2026-07-31):** bu adımda denenmedi.
  - Talimattaki koşul: B2 limiti yükseltilince ya da 03:00 TR'den sonra. İkisi de sağlanmıyordu:
    deneme anı 17:13 TR'ydi ve limit artışına dair bir bilgi yoktu.
  - Mac'te o an swap 22,5 GB'ın 21,7 GB'ı doluydu; ingest'in tepe RSS'i ~1,2 GB.
  - 403 döngüsüne girmemek için bilerek denenmedi. Komut `docs/ops.md`'deki ingest-b2 satırı,
    `--from 2026-04-26 --to 2026-07-31`.
- **Açık kalan riskler:**
  1. **Takas kontrolü Faz 5'e kadar anlamlı.** Bugünkü modeller İBB dedektör verisiyle eğitildi,
     yani yönün "gerçek" profilini taşıyorlar. Faz 5 modelleri eşlenen segmentin kendi verisiyle
     yeniden eğitince model takaslı eşlemeyi de öğrenir ve kontrol hiç tetiklenmez. 5.4 notu bunu
     yazıyor: karşılaştırma eğitim profiline karşı yapılmalı.
  2. **Seviye farkı.** TKM gece 12–19 km/s daha düşük. MAE seviyeye duyarlı. "İki yön birden" şartı
     ortak ofseti büyük ölçüde sadeleştirir; Kartal'da iki yönün profili çok benzediği için kontrol
     zayıf kalabilir. Bu durumda alarm gelmez, takas kanıtı da çıkmaz.
  3. **Yeniden eşleme paralel yolu seçebilir.** 200 m içinde aynı yönde veri gelen bir yan yol ya
     da rampa en yakın aday olabilir. Warning mesajı uzaklığı ve açı farkını yazar; şüphelenilirse
     `find_nearest_segments` ile kontrol et. Başka bir lokasyonun segmenti aday olmaktan dışlanmıyor;
     karşı yön zaten açı filtresine takılır.
  4. **Dev DB'de bırakılan veri:** 12 lokasyonun 2026-11-14 → 12-16 `tkm_segment` satırları ve
     yeniden hesaplanmış 15 Temmuz değerleri. Zararsız; testler 2020 tarihli ve rollback'li.

#### Faz 3b — Review düzeltmeleri (2026-12-18)
- **Branch / PR:** `faz-3b-duzeltme` (`main` @ `ce5a8ec`'den, PR #10 merge'ü sonrası) ·
  https://github.com/oguzhangkckc/python-traffic-prediction/pull/11
  `faz-3b-esleme`'de merge edilmemiş commit yoktu; taşınacak bir şey çıkmadı.
- **Yapılanlar — Engelleyici 1 (bin deposunda tam gün kısmi günle eziliyordu):**
  1. `BinStore.day_hours(day)` yalnız `bin_start`'ı okur. `BinStore.merge_day(day, table)`:
     - gün yoksa yazar;
     - varsa (`segment_id`, `bin_start`) anahtarında left-anti join yapar; çakışmada mevcut satır kalır;
     - birleşimi geçici dosya + rename ile atomik yazar;
     - gün başına `fcntl` kilidi tutar (`date=…/.lock`).
     `src/segment_forecast/store.py`. `hour_ranges()` saat kümesini "00–02, 05" biçiminde yazar.
  2. `ingest_local` / `ingest_from_b2`'ye `merge=True` eklendi. Dört backfill fetcher'ı da artık
     yalnız birleştiriyor: `LocalArchiveFetcher`, `ArchiveB2Fetcher`
     (`src/services/location_worker.py`) ile `_CliLocalFetcher`, `_CliB2Fetcher`
     (`src/scripts/backfill_location_measurements.py`). `ingest` / `ingest-b2` CLI'larının açık
     `--overwrite`'ı aynı kaldı.
  3. `DayFetcher.can_fetch(day, hours)`: `backfill_missing` günün bekleyen saatlerini geçiriyor.
     - Yerel fetcher'lar yalnız bekleyen ∩ (yerel dosya saatleri − depo saatleri) boş değilse çalışır
       (`local_hours_to_add`).
     - Dört fetcher da `day_settled` kuralına uyar (gün bittikten 2 sa sonra; bugün yazılmaz).
     - CLI artık bunu da yapıyor; `B2_SETTLE` / `_day_settled` tek `location_measurements.day_settled`
       oldu.
  4. `export_daily_segment_bins` (`src/services/segment_forecast_worker.py`), penceredeki (son 20 gün,
     bugün hariç) her gün için `segment_traffic_15m`'deki saatleri depodaki saatlerle karşılaştırır.
     - Eksik saat varsa (gün yoksa: hepsi) yalnız o saatleri 15m'den çeker ve `merge_day` ile yazar.
     - Log satırı: `2026-12-17 ← 15m, 13 saat (00–12), N satır eklendi`.
  5. `python -m src.segment_forecast.cli store-status --store <dir> [--from --to] [--incomplete]`:
     gün, saat (`24/24` ya da `EKSİK 00–12`), satır ve özet satırı. `docs/ops.md` "Bin deposunun
     durumu".
- **Yapılanlar — Engelleyici 2 (kısmi TKM kesintisinde toplu ve kalıcı yeniden eşleme):**
  1. **Kapsama kapısı:** son 24 saatte `speed_kmh`'si dolu DISTINCT segment / `segment_geometry`
     satır sayısı < `LOCATION_GUARD_MIN_COVERAGE` (0.80) ise:
     - hiçbir şey yazılmaz;
     - alarm resolve edilmez;
     - warning log düşülür ve `{"skipped": "kapsama %NN", "coverage": …}` döner.
     Kapı geçilince çıktıda `coverage` yine var (`guard_mappings`, `location_guard.coverage_ratio`).
  2. **Toplu sınır:** bir turda kırık lokasyon > `LOCATION_GUARD_MAX_REMAPS` (3) ise:
     - hiçbiri yeniden eşlenmez;
     - tek critical gider (`location_mapping:_bulk`): "N lokasyon aynı anda kayıp; muhtemelen
       kaynak/geometri sorunu; eşlemeler değiştirilmedi: KOD [ids], …".
     Sınırın altındaki turda bu anahtar resolve edilir. Sağlam lokasyonların anahtarları her
     durumda resolve edilir.
  3. `config/settings.py` `LocationGuardSettings`, `.env.example` (yorumlu).
- **Yapılanlar — engelleyici olmayanlar:**
  - `RemapPlan.describe()`: "Geçmiş saatler eski segmentle kaldı; gerekirse: python -m
    src.scripts.recompute_location_history --codes <KOD> --dry-run".
  - `docs/ops.md`: kapsama kapısı, toplu sınır, `location_mapping:_bulk` alarm satırı, "Bin deposu asla
    kısalmaz" ve CLI'da da settle kuralı.
  - 5.4 notu eklendi (yukarıda). **Not:** review'daki "8 yeni lokasyonun modeli yok, tahmini yok"
    bilgisi repoyla çelişiyor: 12 modelin hepsi git'te ve imajda, `generate_predictions` tüm aktif
    lokasyonlarda koşuyor. Not doğrulanmış bilgiyle yazıldı; Pi'de kontrol için SQL notta.
  - `job_manager.py`: `export_daily_segment_bins` ve `sync_location_segments` **açıklamaları**
    yeni davranışa göre güncellendi. Adlar ve zamanlamalar aynı.
- **Ek iş — yön doğrulama raporu (salt okunur):**
  - Betik: `src/scripts/check_mapping_direction.py`; rapor: `docs/reports/yon_dogrulama.md`.
  - **Referans:** `datasets_for_preprocessing/locations/<kod>.csv` (gitignore'da, yalnız yerelde).
    İBB dedektörü, 2025-01-01 → 2025-11-30; gidiş = `GIDISHIZ`, dönüş = `DONUSHIZ`, çiftin iki
    yönü aynı dedektörden.
  - **Güncel:** Mac'teki `segment_bins`, 2026-11-14 → 12-16, 0019 sonrası eşleme.
  - **Saat kayması:** 0 (ort. r 0.81; −3: 0.48, +3: 0.30). 2025 verisi zaten TR saatinde.
  - **Sonuç: takas şüphesi yok.**
    - 15 Temmuz *uyumlu* (Δr +0.25, ΔMAE +9.4). Ayırt edici saatler 12–16 TR; 2025'te gidiş ~40,
      dönüş ~70 km/s.
    - Kartal *belirsiz*, ama takas yönünde değil (Δr +0.06, ΔMAE −0.4).
    - Kumkapı *uyumlu*, ama yalnız gidiş tarafına dayanıyor; dönüş profilleri düz.
    - Çağlayan, Kozyatağı ve FSM *uyumlu*.
  - Kontrol olarak eski 15 Temmuz eşlemesi ([10444]/[444]) r'de takası gösteriyor (Δr −0.14).
  - Eşleme değiştirilmedi, migration yazılmadı.
- **Plandan sapmalar:**
  1. **Madde 4'teki saat kümesi** `SELECT DISTINCT date_trunc('hour', bin_start)` ile değil,
     `generate_series` saatleri üzerinde saat başına `EXISTS` ile alınıyor (`_HOURS_SQL`).
     - Küme aynı: `test_export_hours_sql_matches_distinct_date_trunc` iki sorguyu dev DB'de
       karşılaştırıyor.
     - Neden: DISTINCT, 20 günlük ~25M satırı Pi'de tarar; EXISTS `bin_start` indeksinde ilk satırda
       durur.
  2. **`merge_day`'e gün kilidi eklendi** (istenmemişti). `backfill_location_measurements` (:25,
     timeout 30 dk) ile 00:40 export'u aynı günü aynı anda birleştirebilir; docker exec ile koşan CLI
     de öyle. Kilit olmasa biri diğerinin eklediğini okuma–yazma arasında kaybederdi.
  3. **B2 fetcher'larında saat filtresi yok.** Yalnız birleştirir ve settle kuralına uyar. B2'deki
     saatleri öğrenmek ayrı listeleme çağrısı demek; B2 varsayılan kapalı.
  4. **Madde 11'deki bilgi düzeltildi** (yukarıda); karar sizde.
- **Yeni env değişkenleri:** `LOCATION_GUARD_MIN_COVERAGE=0.80`, `LOCATION_GUARD_MAX_REMAPS=3`
  (`.env.example`). `.env`'e dokunulmadı.
- **Migration'lar:** yok.
- **Test çıktısı:**
  - `REDIS_PORT=6380 REDIS_PASSWORD= pytest tests/unit -q` → `295 passed, 1 warning in 11.93s`
  - `pytest tests/integration -m integration -q` → `20 passed in 18.75s` (dev compose + 6380 Redis)
  - `ruff check --select F,E9,B <değişen/yeni 18 .py>` → `All checks passed!`
  - `python -m src.services.job_manager` → 19 job, adlar ve zamanlamalar `main`'dekiyle aynı.
- **Kabul kriterleri kanıtı (review'un madde 6 ve 9 testleri):**

  | İstenen | Test |
  |---|---|
  | Tam depo günü + kısmi yerel fetch → satır azalmıyor, saatler birleşim | `test_bin_store_merge.py::test_partial_local_fetch_into_full_store_day_unions_hours` (gerçek `ingest_local`), `::test_merge_day_keeps_existing_rows_and_never_shrinks`, `::test_local_fetch_completes_store_day_that_lost_hours` |
  | CLI fetcher bugünü yazmıyor | `::test_cli_fetchers_never_write_today_or_unsettled_day`, `::test_day_settled_rule` |
  | Export 13–23 saatli günü 15m'den 24 saate tamamlıyor | `::test_export_completes_partial_store_day_from_15m` (12-17 13–23 → 24; 12-18 yoktu → 24; yalnız eksik saatler çekiliyor) |
  | Tam günde export no-op | `::test_export_full_day_is_noop_and_missing_day_is_written` |
  | Yerel saatler depo saatlerinin alt kümesiyken fetch yok | `test_b2_download_breaker.py::test_local_fetcher_rules` (alt küme → hayır; 13–23 depo + yerel {2,20}: bekleyen {2,3} → evet, {3,4} → hayır, {20} → hayır) |
  | store-status eksik saatleri işaretliyor | `test_bin_store_merge.py::test_store_status_marks_missing_hours`; Mac deposunda: `2026-11-14  13/24  636.589  EKSİK 00–10` (toplamanın başladığı gün), `özet: 33 gün … 32 tam, 1 eksik saatli, 0 yok` |
  | Kapsama %50 → UPDATE yok, skipped, resolve yok | `test_location_guard.py::test_guard_skips_on_low_coverage_without_writing_or_resolving`; dev DB'de `test_guard_low_coverage_writes_nothing` |
  | 4 kırık (hepsinin adayı var) → UPDATE yok, tek critical | `::test_guard_bulk_breakage_changes_nothing_and_fires_one_critical` |
  | Sınırda (3) yeniden eşleme sürüyor, `_bulk` resolve | `::test_guard_at_limit_remaps_and_resolves_bulk_key` |
  | Mevcut tekli remap testi geçiyor + recompute ipucu | `::test_guard_single_remap_warning_points_to_recompute`; entegrasyon `test_guard_*` (20 passed) |

- **Canlıya alırken yapılacak tek seferlik işler:**
  1. Deploy sonrası depo durumu:
     `docker exec traffic_worker python -m src.segment_forecast.cli store-status --incomplete`.
     2026-12-17 ve 12-18 eksik görünmeli (12-17: 13–23, 12-18: 00–06).
  2. İlk 00:40 UTC'den sonra worker logunda `export_daily_segment_bins: 2026-12-17 ← 15m, …` ve
     `2026-12-18 ← 15m, …`. Ardından aynı `store-status --incomplete` iki gün için boş dönmeli
     (24/24). 15m retention 21 gün; bu pencere içinde kendiliğinden düzelir.
  3. İlk 05:00 UTC'den sonra `sync_location_segments: {… "coverage": 0.9x …}`. Kapsama 0.80 altında
     görünürse `skipped` satırı gelir; bu, TKM kısmi veri veriyordur.
  4. Takas kontrolünün n'i için 5.4 notundaki `predictions` sorgusu (8 lokasyonun tahmini var mı).
- **Açık kalan riskler:**
  1. **20 günden eski kısa günler kendiliğinden düzelmez** (15m retention 21 gün). Mac deposunda
     2026-11-14 00–10 eksik; bu, toplamanın başladığı gün, veri hiç yok. Daha eski bir gün kısa
     kalırsa yolu `ingest-b2 --overwrite` (`docs/ops.md`).
  2. **Kapsama paydası `segment_geometry`.** Geometri tablosu TKM'nin şu an servis ettiğinden çok
     büyürse (haftalık senkron) kapsama düşük görünüp guard sürekli atlayabilir. Log satırındaki
     `coverage` ile izlenir; gerekirse eşik ayarlanır.
  3. **Kartal ve Kumkapı'da temsil sorusu** (yön değil): [10325] gece ~100 km/s, dedektör 75–86.
     [2095] akşam 27 km/s, dedektörün 2025'teki en düşüğü 52. Yön raporunda ayrıntı var; karar sizde.

### Faz 4a — Arşiv kurtarma, indirme yolu, koşullu silme, monitor
- **Branch / PR:** `faz-4a-arsiv-kurtarma` (`main` @ `f95d224`'dan) ·
  https://github.com/oguzhangkckc/python-traffic-prediction/pull/9
- **Kapsam:** kullanıcının 2026-12-17 talimatındaki 4a.1–4a.11 + plan 4.1, 4.2, 4.3'ün
  backlog/failed/retry kısmı. 4.4 (restore drill), 4.5 ve 4.3'ün auth/kota kalıbı Faz 4b'de.
- **Yapılanlar:**
  - **4a.6 Tek rclone komut tabanı** — `src/infrastructure/rclone.py`:
    - `rclone_base()`: config + ağ bayrakları (`--contimeout 15s --timeout 120s
      --low-level-retries 3 --retries 3 --no-update-modtime`) + çağıranın bayrakları +
      `ARCHIVE_RCLONE_EXTRA_ARGS` (en sonda; env aynı bayrağı ezebilir).
    - `uploader._rclone_base` ve `segment_forecast/ingest.rclone_copy_days` buradan türer.
      İndirme zaman aşımı gün başına 120 sn (eskiden ağ bayrağı yoktu, gün başına 600 sn takılıyordu).
    - Yardımcılar: `list_files` (lsjson; dizin yoksa `{}`, başka her hata `RcloneError`),
      `cat_file`, `list_top_dirs`.
  - **4a.7 Ayrı indirme remote'u** `ARCHIVE_DOWNLOAD_REMOTE` (boşsa `ARCHIVE_B2_REMOTE`;
    `rclone.download_remote()`). Bunu kullananlar: `ingest_from_b2` (backfill, `ingest-b2`), B2 erişim
    kontrolü, kurtarmanın `.sha256` okuması. Yükleme, doğrulama ve listeleme `ARCHIVE_B2_REMOTE`'ta
    kaldı. Sebep yorumda (`config/settings.py`, `rclone.py`) ve `docs/ops.md`'de.
  - **Gerçek doğrulama.** Eski `verify_remote_file` hiçbir şey kontrol etmeden `True` dönüyordu. Artık
    yükleme remote'unun listelemesinden boyut + SHA-1'i yerel dosyayla karşılaştırıyor (B2 Class C,
    indirme yok); hash dönmezse doğrulanmış sayılmaz.
  - **4a.3 Head-of-line blocking** — `src/scripts/archive/scheduling.py`:
    - `select_hours`: vadesi gelmiş en yeni saat + kalan bütçeyle (`ARCHIVE_MAX_CATCHUP_HOURS`) en
      eskiler.
    - `retry_delay`: 1, 2, 4, 8, 16, 24, 24 … saat (`archive_state.last_attempt_at`, migration 0018).
    - `archive_segment_traffic` yalnız DB'de verisi olan aralığa bakar; verisi silinmiş saatler
      kurtarmanın işi.
  - **4.2 + 4a.1 pipeline** (`pipeline.archive_one_hour`):
    - Retry önce geçerli yerel kopyayı (sha256 tutuyorsa) kullanır, DB'den yeniden export etmez.
    - Önceki export satır içeriyordu ama DB'de veri yok ve geçerli kopya yoksa `SourceMissingError`:
      eskiden aynı yola boş parquet yazılabiliyordu.
    - Yerel kopya verify'dan sonra silinmez; `ARCHIVE_LOCAL_KEEP_DAYS` boyunca backfill kaynağıdır.
  - **4a.1 + 4a.2 Kurtarma** — `src/scripts/archive/recovery.py`, job `recover_archive` (her saat :50),
    CLI `python -m src.scripts.archive.recover [--dry-run] [--limit N]`:
    - Aday: bitmemiş (pending/exported/uploaded/failed) ve DB'de verisi olmayan saat.
    - Sınıflandırma:

      | Durum | Eylem |
      |---|---|
      | yerel kopya sha256 ile tutuyor, B2'de aynısı var (boyut + SHA-1) | yüklemeden verified → cleaned |
      | yerel kopya tutuyor, B2'de yok | yükle → doğrula → verified → cleaned (tur başına 12) |
      | yerel kopya tutmuyor | dokunulmaz, `error`'a not, raporda listelenir |
      | yerel yok, B2'de var | `.sha256` eşi indirme remote'undan okunur + boyut → verified |
      | yerel yok, B2'de yok (listeleme başarılı) | `lost` + tek mesajda aralık özeti |
      | B2 listelenemedi | karar yok (sonraki tur) |

    - Bir ortamda ilk tur dry-run: hiçbir şey değiştirmez, raporu Telegram'a gönderir (Redis
      `archive:recovery:dry_run_at`). `ARCHIVE_RECOVERY_ENABLED=false` kapatır.
    - Yüklemeler de geri çekilmeye uyar (`is_due`); 600 sn yumuşak bütçe.
  - **4a.4 Monitor** (`monitor_checks.ArchiveStats`, `monitor_worker.archive_stats(now)`):
    - `archive_failed` / `archive_retry` / `archive_backlog` yalnız DB'de verisi olan saatlerden.
      Backlog = DB'de verisi olan arşivlenmemiş en eski saatin yaşı (`generate_series` + `EXISTS`,
      tablo taraması yok).
    - Verisi kalmamış bitmemiş saatler ayrı `archive_recovery_pending` warning'i.
    - `lost` hiçbir kontrole girmez; `monitor:status`'ta `archive_lost_hours` olarak görünür.
  - **4a.9 B2 erişim kontrolü** (`b2_access`): `monitor_system` içinde 6 saatte bir (sonuç Redis
    `monitor:b2_access`'te), yükleme remote'unda kök listeleme + indirme remote'undan en son
    arşivlenmiş saatin `manifest.json`'u, 30 sn. Mesaj: `B2'de yeni bir alan adı engellenmiş olabilir:
    indirme (b2s3:traffic-archive): …`.
  - **4a.8 İndirme devre kesici** — `src/services/b2_download_breaker.py`: arka arkaya 2 hata → 24 sa
    kapalı + tek warning (`AlertManager.notify_event`, durumsuz). Süre dolunca tek deneme (yarı açık).
    `ArchiveB2Fetcher` açıkken hiç denemez.
  - **4a.10 Yerel kopyalar** — `src/scripts/archive/local_copies.py`, `cleanup_archived_data` sonunda:
    verified/cleaned kopyalar 35 gün sonra; disk %80'i aşarsa en eskiden erken. Bitmemiş saatlerin
    kopyasına dokunulmaz. Backfill sırası 15m → bin deposu → **yerel arşiv** (`LocalArchiveFetcher`,
    `ingest_local`, çalıştırma başına 2 gün) → indirme remote'u (1 gün, devre kesici kapalıysa).
    Elle backfill CLI'ı da aynı sırayı kullanır.
  - **4.1 / 4a.5 Koşullu silme:**
    - Migration `0018_archive_recovery_and_conditional_retention`: `remove_retention_policy(
      'segment_traffic', if_exists => TRUE)` + `archive_state.last_attempt_at`. İdempotent; downgrade
      10 günlük policy'yi geri koyar.
    - `src/scripts/archive/backstop.py`, job `enforce_retention_backstop` (her saat :40):
      - `ARCHIVE_BACKSTOP_DAYS`'ten eski saat yalnız verified ya da geçerli yerel kopyalıysa silinir.
      - Değilse silinmez, `archive_backstop_blocked` critical.
      - Disk `ARCHIVE_EMERGENCY_DISK_PCT`'yi aşarsa en eski saatler (tur başına ≤ 24) önce yerel
        parquet'e export edilip silinir. Export olmazsa silinir, `lost` olur, critical olay.
  - **4a.11 `docs/ops.md`:**
    - alarm tablosu (3 yeni anahtar + tek seferlik olaylar);
    - yeni "Arşiv (B2) ve kurtarma" bölümü (job'lar, durumlar, ilk tur, CLI);
    - "B2 indirme yolu (BTK engeli)": `b2s3`'ün nedeni, container'a ekleme ve anahtar yenileme
      (gizli istem, komut satırında anahtar yok);
    - "Bin deposunu Pi dışında üretip kopyalama" (3b'den alındı, `ARCHIVE_DOWNLOAD_REMOTE` +
      `--memory-limit` ile güncellendi).
  - `.env.example`'a Faz 4a bölümü, `CLAUDE.md` güncellendi; plan 4.4 → Faz 4b (yukarıda).
- **Plandan sapmalar ve nedenleri:**
  1. **Migration numarası.** 0018'i Faz 4a aldı. Faz 3b adım 2'nin eşleme migration'ı (planda
     "0018") 4a merge edildikten sonra `0019` olacak.
  2. **Doğrulama sha256 değil SHA-1 ile** (TODO.md ilke 2: "boyut + sha256").
     - B2 API sha256 vermez. sha256'yı uzaktan doğrulamak dosyayı indirmeyi gerektirir: BTK
       engeli + Class B kotası.
     - Kullanılan zincir: yerel dosyanın sha256'sı `archive_state`'tekiyle aynı (export ya da
       `valid_local_copy`), uzak nesnenin SHA-1'i yerel dosyanınkiyle aynı. Yani uzak içerik kayıtlı
       sha256'lı dosyayla aynı. `.sha256` eşi de B2'ye yükleniyor.
     - İndirerek tam sha256 kontrolü 4b'nin restore drill'i.
     - Eskisi hiçbir şeye bakmıyordu; bu, ilkeye eskisinden çok daha yakın.
     - Review'da kabul edildi; TODO.md ilke 2'nin metni buna göre güncellendi.
  3. **Koşullu silme TODO.md ilke 1'den ("yalnız verified ise silinir") ayrılıyor.** Geçerli yerel
     kopyalı saat de silinir, disk acil durumunda kopyasız saat de. Plan 4.1 ve talimat 4a.5 bunu
     açıkça istiyor. Önceki durum (0012) koşulsuz siliyordu. Review'da kabul edildi; TODO.md ilke 1'in
     metni buna göre güncellendi.
  4. **Yerel kopya verify'dan sonra silinmiyor** (eskiden hemen siliniyordu). Talimat 4a.1 "yalnız
     verify sonrası sil", 4a.10 "35 gün sonra" diyor; ikisi birlikte uygulandı. Disk etkisi: saat
     başı ~2.7 MB → 35 günde ~2.3 GB; %80 üstünde erken budama var.
  5. **Talimatta olmayan durum: yerel kopya yok ama B2'de nesne var.** `.sha256` eşi (64 bayt)
     indirme remote'undan okunup `archive_state.sha256` ve boyutla karşılaştırılıyor. Böyle saat
     prod'da muhtemelen yok; dry-run'da sayısı görünür.
  6. **`lost` için B2 listelemesi başarılı olmalı.** Listeleme hatasında (kota, ağ) saat `lost`
     yapılmaz; yanlışlıkla kayıp ilan etmemek için.
  7. **4.5 ve 4.3'ün auth/kota kalıbı da 4b'ye** (talimat yalnız 4.4'ü söylüyordu). İkisi de B2'ye yeni
     yazma/okuma yolları; restore drill ile aynı PR'da daha anlamlı.
  8. **`--no-check-certificate`** ilk sürümde yalnız yükleme yolunda kalmıştı (eski `_rclone_base`'den).
     Review'da gerekçesiz bulundu ve kaldırıldı; artık hiçbir rclone komutunda yok.
  9. **Yeni job'lar `_JOBS` listesinin sonuna eklendi** (cleanup'ın yanına değil). Kayıt sırası
     testi ilk adların sırasını sabitliyor; 16 mevcut job'un adı ve sırası aynı.
- **Yeni env değişkenleri:** `ARCHIVE_DOWNLOAD_REMOTE`, `ARCHIVE_LOCAL_KEEP_DAYS` (35),
  `ARCHIVE_BACKSTOP_DAYS` (10), `ARCHIVE_EMERGENCY_DISK_PCT` (90), `ARCHIVE_RECOVERY_ENABLED` (true),
  `ARCHIVE_RECOVERY_HOURS_PER_RUN` (12). Hepsi `.env.example`'da.
- **Migration'lar:** `0018_archive_recovery_and_conditional_retention`. Dev'de:
  ```
  upgrade 0017 -> 0018
    retention job'ları: policy_retention|segment_traffic_15m   (segment_traffic'inki yok)
    archive_state.last_attempt_at|timestamp with time zone
  downgrade 0018 -> 0017
    policy_retention|segment_traffic|10 days ; policy_retention|segment_traffic_15m|21 days ; kolon 0
  upgrade → stamp 0017 → upgrade (yeniden koşma): hata yok, retention job 1 (15m), kolon 1, 0018 (head)
  ```
- **Test çıktısı:**
  ```
  $ pytest tests/unit -q
  ======================== 256 passed, 1 warning in 9.85s ========================
  $ REDIS_PORT=6380 pytest tests/integration -m integration -q
  ============================== 13 passed in 5.59s ==============================
  $ ruff check --select F,E9,B <değişen 40 .py dosyası>
  All checks passed!
  ```
  - Yeni test dosyaları: `test_archive_scheduling.py`, `test_archive_pipeline.py`,
    `test_archive_recovery.py`, `test_archive_retention.py`, `test_rclone.py`,
    `test_b2_download_breaker.py`, `tests/integration/test_archive_integration.py`.
  - Mevcutlar güncellendi: monitor, location, heartbeat, notify; `conftest.py`'a bellek içi
    `FakeArchiveState`.
  - rclone gerektiren testler yerel rclone'la (local backend, B2 yerine klasör) koşar; rclone yoksa
    atlanır.
  - Entegrasyon testi dev'deki 220.201 satırı transaction içinde siler ve geri alır (sonra sayım aynı).
- **Kabul kriterleri kanıtı:**

  | Kriter | Kanıt |
  |---|---|
  | En eski 3 saat sürekli başarısızken yeni saatler arşivleniyor | `test_oldest_three_hours_failing_forever_do_not_block_new_hours`: 72 saatlik simülasyon (gerçek `archive_segment_traffic`, sahte pipeline). Her yeni saat ilk turunda tek denemeyle verified; tur başına ≤ 3 deneme; takılı saatin denemeleri arası 1, 2, 4, 8, 16, 24 sa |
  | Arşiv başarısızken 10 günü geçen saat silinmiyor / yerel export varken siliniyor | `test_backstop_deletes_only_archived_or_locally_copied_hours` (verified + yerel kopyalı silindi, ikisi blocked); entegrasyonda gerçek DELETE ile aynı |
  | Disk acil durumu | `test_emergency_exports_then_deletes_oldest_until_disk_recovers` (export → sil; export hatası → `lost` + critical; disk inince durur), `test_backstop_job_fires_and_resolves_blocked_alarm` |
  | 4.2 upload/verify hatasında yerel parquet kalıyor, retry yerel dosyayı kullanıyor | `test_upload_failure_keeps_local_copy`, `test_verify_detects_remote_content_mismatch`, `test_retry_reuses_valid_local_copy_without_reexport`, `test_hour_without_rows_or_local_copy_is_not_exported_empty` |
  | Migration idempotent | yukarıdaki dev komutları |
  | Kurtarma: yükleme/yüklemeden verified/lost + tek mesaj/tur sınırı | `test_run_recovers_marks_lost_once_and_leaves_mismatch`, `test_upload_batch_is_limited_and_backed_off_hours_wait`, `test_listing_error_never_marks_lost`; entegrasyonda gerçek şemayla uçtan uca |
  | İlk koşu dry-run raporu | `test_recover_archive_job_first_run_is_dry_run_with_report` + dev simülasyonu (aşağıda) |
  | Monitor: backlog yalnız verisi olan saatlerden, lost sessiz, kurtarma ayrı warning | `test_archive_backlog_from_oldest_unarchived_hour_with_data`, `test_recovery_pending_is_a_separate_warning_and_lost_enters_no_check`, `test_recovery_pending_warns_separately_and_lost_stays_silent`; gerçek SQL: `test_archive_stats_backlog_only_from_hours_with_data` |
  | Tek rclone tabanı, indirme remote'u, ≤ 120 sn/gün | `test_base_has_network_flags_then_own_flags_then_env_extras`, `test_ingest_downloads_from_download_remote_with_per_day_timeout` |
  | Devre kesici | `test_two_consecutive_failures_close_for_24h_with_one_warning`, `test_b2_fetcher_trips_breaker_then_skips_every_day` |
  | B2 erişim kontrolü 6 sa'de bir | `test_b2_access_probe_runs_every_6_hours_and_warns` |
  | Yerel kopya süresi / %80 erken budama | `test_prune_expired_and_early_only_for_archived_hours` |
  | JOB_REGISTRY adları değişmedi | `python -m src.services.job_manager`: ilk 16 job aynı ad ve sırada, sonda `enforce_retention_backstop` (Her saat :40) ve `recover_archive` (Her saat :50) |
  | Kurtarma sonrası prod'da arşiv alarmı açık kalmamalı | Prod'da doğrulanacak (tek seferlik işler 4). Mantık: 285 saat DB'de verisi olan aralığın dışında, deploy sonrası ilk monitor turunda `archive_failed`/`archive_retry` kapanır. Yerine `archive_recovery_pending` warning'i açılır; saatler `cleaned` ya da `lost` olunca kapanır |

  **Dry-run çıktısı — dev simülasyonu** (prod sayıları değil; prod komutu tek seferlik işler 3'te).
  Kurgu: dev DB'ye prod'daki gibi 285 `failed` satır (2026-08-11 → 2026-11-13, her gün UTC 11/12/13,
  retry 23–239); yerel kopyaların 280'i tutuyor, 3'ü bozuk, 2'si yok; "B2" klasöründe yalnız 2026-11-14
  sonrası var.
  ```
  $ python -m src.scripts.archive.recover --dry-run
  Kurtarma adayı (bitmemiş, DB'de verisi yok): 285 saat, 95 gün, 2026-08-11 11:00 → 2026-11-13 13:00 UTC, 95 aralık
  Yerel dosyası olan: 283 · sha256 tutan: 280 · tutmayan: 3
  B2'de aynısı zaten var (yüklemeden verified): 0
  Yerel kopyadan yüklenecek: 280 (tur başına 12)
  Yerel yok, B2'de var (.sha256 ile doğrulanacak): 0
  Kayıp (DB, yerel kopya ve B2'de yok → lost): 2 — 2 saat, 1 gün, 2026-08-24 12:00 → 2026-08-24 13:00 UTC, 1 aralık: 2026-08-24 12:00–13:00
  sha256 tutmayan saatler: 3 saat, 3 gün, 2026-09-13 12:00 → 2026-11-02 12:00 UTC, 3 aralık: 2026-09-13 12:00, 2026-10-16 13:00, 2026-11-02 12:00
  --dry-run: işlem yapılmadı.
  (archive_state sonrası: failed|285 — değişiklik yok)

  $ python -m src.scripts.archive.recover --limit 3
  … (aynı rapor) …
  Bu tur: kurtarılan 3, lost işaretlenen 2, başarısız 0, sonraki tura kalan 277
  (archive_state: cleaned|3, failed|280, lost|2; "B2" klasöründe 3 parquet + 3 manifest)
  ```
  Simülasyon satırları sonra dev DB'den silindi (`DELETE 285`).
- **Canlıya alırken yapılacak tek seferlik işler:**
  1. Deploy. `migrate` servisi 0018'i koşar; `segment_traffic`'in 10 günlük native retention'ı
     kalkar. Bundan sonra DB'den silmeyi `cleanup_archived_data` ve `enforce_retention_backstop` yapar.
  2. `ARCHIVE_DOWNLOAD_REMOTE=b2s3:traffic-archive` Pi `.env`'de ve `b2s3` remote'u container'da
     zaten var (kullanıcı kurdu). Deploy sonrası doğrula:
     `docker exec traffic_worker rclone lsd b2s3:traffic-archive/segment_traffic/year=2026`.
  3. Kurtarmanın gerçek sayıları:
     - Deploy sonrası ilk :50'de Telegram'a "Arşiv kurtarma — ilk tur (dry-run)" gelir.
     - Beklemeden görmek için: `docker exec traffic_worker python -m src.scripts.archive.recover --dry-run`.
     - Gerçek kurtarma ikinci turda başlar (tur başına 12 saat → 285 saat ≈ 24 saat). Hızlandırmak
       için: `docker exec traffic_worker python -m src.scripts.archive.recover --limit 48`.
     - Raporu görmeden hiçbir şey yüklenmesin istersen: deploy'dan önce
       `ARCHIVE_RECOVERY_ENABLED=false`; CLI dry-run'a bak, sonra `true` + worker'ı yeniden başlat.
       CLI job kapalıyken de çalışır. Job açıldığında ilk turu yine yalnız rapor gönderir.
     - sha256 tutmayan saatler kendiliğinden çözülür: okunup satır sayısı tutanlar yeniden hash'lenip
       yüklenir, tutmayanlar `/var/lib/traffic-archive/exports/_quarantine/`'e taşınır (B2'de de yoksa
       `lost`). `_quarantine/`'deki dosyaları inceleyip elle sil.
  4. Kurtarma bitince: `curl -s https://traffic.oguzhangokcekoca.com/api/v1/health` →
     `open_alerts` içinde `archive_*` kalmamalı. "Arşivde kalıcı kayıp saatler" mesajı bir kez gelir.
  5. (İsteğe bağlı) `SECRET_EXPIRY_B2_DOWNLOAD_KEY=YYYY-MM-DD` (b2s3 anahtarının süresi verildiyse).
  6. `--no-check-certificate` kalktı: deploy sonrası ilk `archive_segment_traffic` turunda (:10) yeni
     saat `verified` olmalı ve `docker logs traffic_worker 2>&1 | grep -i 'x509\|certificate'` boş
     dönmeli. Yükleme host'unda TLS sorunu çıkarsa arşivleyici saati `failed` bırakır, veri silinmez.
- **Soru (reviewer / kullanıcı):** ~~Yükleme komutundaki `--no-check-certificate` bilinçli mi?~~
  Cevaplandı: gerekçesiz, review'da kaldırıldı.
- **Açık kalan riskler:**
  1. Prod'daki 771 MB'lık yerel klasörün gerçekten bu 285 saatin tam parquet'leri olduğu
     varsayım. Dry-run hangilerinin tuttuğunu gösterecek. Tutmayanlar artık elle karar beklemiyor
     (review düzeltmesi 1), kalıcı `archive_recovery_pending` warning'i oluşmuyor.
  2. Yerel kopyalar artık 35 gün kalıyor (~2.3 GB). Disk küçükse %80 erken budaması devreye girer.
     Bu, backfill'in yerel kaynağını kısaltır.
  3. Disk acil durumunda export da başarısız olursa veri silinir (`lost` + critical). Plan 4.1'in
     bilinçli seçimi.
  4. B2 indirme kotası (Class B) hesap genelinde. Mac'teki `ingest-b2` koşuları Pi'nin indirmesiyle
     aynı kotayı paylaşır; 2026-12-16'da kota doldu (00:00 UTC'de sıfırlanır).
  5. Faz 3b dalıyla çakışma. Şu dosyalarda merge çakışması bekleniyor: `docs/ops.md` (bin deposu
     bölümü bu PR'da güncellendi), plan dosyasının sonu (raporlar), `CLAUDE.md` STATUS. 3b,
     main'e rebase edilirken çözülecek; eşleme migration'ı 0019 olacak.

#### Review düzeltmeleri (2026-12-17)
Reviewer: engelleyici bulgu yok; aşağıdaki 5 madde aynı branch'te yapıldı.

1. **sha256'sı tutmayan yerel kopyalar artık kendiliğinden çözülüyor** (eskiden sonsuza dek `failed`
   kalıp `archive_recovery_pending` warning'ini açık tutuyordu). `recovery.py`:
   - Dosya pyarrow ile tüm row group'ları okunarak sayılıyor (`parquet_row_count`); yalnız footer'a
     bakmak bozuk sayfaları yakalamazdı.
   - **Okunuyor ve satır sayısı `archive_state.row_count` ile aynı** →
     - `.sha256` eşi yeniden yazılıyor (`archive_one_hour` eşi yalnız yoksa yazar; eski hash'li eş
       B2'ye gitmesin diye);
     - `sha256` ve `file_size_bytes` güncelleniyor, eski sha `error` alanına yazılıyor
       ("sha256 güncellendi (eski: …)");
     - saat normal yoldan devam ediyor: B2'de aynısı varsa yüklemeden `verified`, yoksa yükleme
       (tur sınırı ve geri çekilme aynı).
   - **Okunamıyor, satır sayısı farklı ya da `row_count` boş** →
     - saat klasörü `<ARCHIVE_LOCAL_DIR>/_quarantine/segment_traffic/…/hour=HH/`'e taşınıyor
       (silinmiyor; hedef doluysa `hour=HH.1`);
     - sonra saat yerel kopyası yokmuş gibi ele alınıyor. B2'de de yoksa `lost` olup tek kayıp
       mesajına giriyor; mesaja "N saatin yerel kopyası … `_quarantine` altına taşındı" ekleniyor.
   - Dry-run'da iki ayrı satır var: yeniden hash'lenecekler ve karantinaya gidecekler (saat
     aralıklarıyla).
   - `LOCAL_MISMATCH` ve `MISMATCH_NOTE` kaldırıldı; plan tuple'ı `PlanItem` dataclass'ı oldu.
   - `_quarantine/`'i yerel kopya temizliği ve backfill görmez: ikisi de `<local_dir>/segment_traffic`
     altına bakar.
   - Testler (`tests/unit/test_archive_recovery.py`):
     - `test_inspect_mismatched`: geçerli, kesik ve parquet olmayan dosya; satır sayısı farkı;
       `row_count` boş.
     - `world` fixture'ına okunan ama sha'sı tutmayan G saati eklendi; C saati bozuk dosya.
     - `test_run_recovers_reshas_quarantines_and_marks_lost_once`: G yeniden hash'lenip yükleniyor,
       uzak `.sha256` eşi yeni hash'i taşıyor; C karantinada ve `lost`; tek mesaj. İkinci turda aday
       kalmıyor (eskiden C kalıyordu).
     - `test_row_count_mismatch_is_quarantined_next_to_earlier_copy`: satır sayısı farkı ve `hour=HH.1`
       soneki.
     - `test_quarantined_hour_with_b2_object_is_verified_not_lost`.
     - `test_resha_with_identical_b2_object_skips_upload`.
2. **`--no-check-certificate` kaldırıldı** (`uploader._rclone_base`). Artık hiçbir rclone komutunda
   yok (`grep -rn no-check-certificate src` boş). Yüklemenin doğrulamalı TLS ile çalıştığı buradan
   denenemedi: B2'ye yazma yasak, testler yerel remote kullanıyor. Kontrol "Canlıya alırken yapılacak
   tek seferlik işler" madde 6'da.
3. **TODO.md ilke 1 ve 2** 4a'nın kabul edilen davranışına göre yeniden yazıldı:
   - silme = B2'de doğrulanmış YA DA aynı diskte geçerli yerel kopyası olan saat;
   - doğrulama = boyut + B2'nin yüklemede hesapladığı SHA-1; tam okuma kontrolü 4b restore drill'inde
     örneklemeyle.
4. **CLI job kapalıyken.** `recover.py` zaten `ARCHIVE_RECOVERY_ENABLED`'a bakmıyordu; bu artık teste
   bağlı.
   - `test_cli_dry_run_works_while_job_is_disabled`: `recovery_enabled=False` ile `main()` `--dry-run`
     koşuyor. Çıkış kodu 0, rapor basılıyor, DB ve dosyalar değişmiyor, engine kapatılıyor; aynı
     ayarla job `None` dönüyor.
   - Aşağıdaki simülasyon da `ARCHIVE_RECOVERY_ENABLED=false` ile koşuldu.
   - CLI docstring'i, `docs/ops.md` ("Kurtarma, ilk tur" ve "sha256'sı tutmayan yerel kopyalar") ve
     tek seferlik işler madde 3 güncellendi.
5. **Plan 4.6 (Faz 4b)** eklendi: B2'nin 403 "cap exceeded" yanıtı ayrı sınıflandırılacak; devre
   kesici ve `b2_access` "B2 günlük kotası doldu" diyecek. 4b kapsam satırı ve kabul kriteri de
   güncellendi.

- **Plandan sapmalar (review düzeltmeleri):**
  1. **Karantinadaki saatin B2'de nesnesi varsa `lost` yapılmıyor**; `.sha256` eşiyle doğrulanıyor
     (talimat "lost yap" diyordu). Yerel dosya bozuk ama B2'de geçerli kopya varsa saat kayıp değil,
     ve `lost` terminal. B2 listelemesi başarısızsa da `lost` yok (sapma 6 ile aynı kural).
  2. **`row_count` boşsa satır sayısı karşılaştırılamıyor → karantina.** Talimattaki "satır sayısı
     tutmuyorsa" kapsamında saydım.
  3. **TODO.md ilke 4'e dokunmadım.** İlke "en eskiden yeniye" diyor; 4a'da sıra "önce vadesi gelmiş
     en yeni saat, sonra en eskiler" oldu. Talimat yalnız 1 ve 2'yi istediği için değiştirmedim;
     istersen onu da güncellerim.
- **Test çıktısı:**
  ```
  $ pytest tests/unit -q
  261 passed, 1 warning in 10.75s      (önce 256; uyarı fastapi/starlette testclient deprecation, önceden vardı)
  $ REDIS_PORT=6380 REDIS_PASSWORD= pytest tests/integration -m integration -q
  13 passed in 6.10s
  $ ruff check --select F,E9,B src/scripts/archive/recovery.py src/scripts/archive/recover.py \
      src/scripts/archive/uploader.py tests/unit/test_archive_recovery.py
  All checks passed!
  $ python -m src.services.job_manager
  18 job; adlar ve sıra değişmedi (… enforce_retention_backstop :40, recover_archive :50)
  ```
- **Simülasyon (dev DB + yerel rclone remote'ları, gerçek küçük parquet'ler):** 285 `failed` saat.
  279'u sha256 tutuyor, 2'sinin yerel dosyası yok. 2'si aynı satırlarla farklı sıkıştırmayla yeniden
  yazılmış (sha tutmuyor, okunuyor). 1'i yarıdan kesik. 1'inde 5 satır eksik.
  ```
  $ ARCHIVE_RECOVERY_ENABLED=false python -m src.scripts.archive.recover --dry-run
  Kurtarma adayı (bitmemiş, DB'de verisi yok): 285 saat, 95 gün, 2026-08-11 11:00 → 2026-11-13 13:00 UTC, 95 aralık
  Yerel dosyası olan: 283 · sha256 tutan: 279 · tutmayan: 4
  sha256 tutmayan, okunabilen ve satır sayısı tutan (sha256 yenilenip yüklenecek): 2 — 2 saat, 2 gün, 2026-09-13 12:00 → 2026-10-16 13:00 UTC, 2 aralık: 2026-09-13 12:00, 2026-10-16 13:00
  sha256 tutmayan, okunamayan ya da satır sayısı tutmayan (_quarantine/ altına taşınacak, B2'de de yoksa lost): 2 — 2 saat, 2 gün, 2026-09-30 11:00 → 2026-11-02 12:00 UTC, 2 aralık: 2026-09-30 11:00, 2026-11-02 12:00
  B2'de aynısı zaten var (yüklemeden verified): 0
  Yerel kopyadan yüklenecek: 281 (tur başına 12)
  Yerel yok, B2'de var (.sha256 ile doğrulanacak): 0
  Kayıp (DB'de ve B2'de yok, geçerli yerel kopya yok → lost): 4 — 4 saat, 3 gün, 2026-08-24 12:00 → 2026-11-02 12:00 UTC, 3 aralık: 2026-08-24 12:00–13:00, 2026-09-30 11:00, 2026-11-02 12:00
  --dry-run: işlem yapılmadı.
  (çıkış 0; archive_state: failed|285, değişiklik yok)

  $ python -m src.scripts.archive.recover --limit 300
  WARNING kurtarma: 2026-09-30 11:00 yerel kopya okunamıyor (ArrowInvalid: Parquet magic bytes not found in footer. …); …/exports/_quarantine/segment_traffic/year=2026/month=09/day=30/hour=11 altına taşındı
  WARNING kurtarma: 2026-11-02 12:00 yerel kopya satır sayısı tutmuyor (dosyada 50, archive_state'te 55); …/_quarantine/…/hour=12 altına taşındı
  WARNING kurtarma: 2026-09-13 12:00 yerel kopya okunabiliyor, 52 satır archive_state ile aynı; sha256 df5a6dbc… → ff28d650…
  WARNING kurtarma: 2026-10-16 13:00 yerel kopya okunabiliyor, 54 satır archive_state ile aynı; sha256 399d727f… → 43f5adff…
  … (aynı rapor) …
  Bu tur: kurtarılan 281, sha256 yenilenen 2, karantinaya taşınan 2, lost işaretlenen 4, başarısız 0, sonraki tura kalan 0
  (30 sn; archive_state: cleaned|281, lost|4; 2026-09-13 12:00'ün yerel ve "B2" .sha256 eşi ff28d6505ce7…)

  $ python -m src.scripts.archive.recover --dry-run
  Kurtarma adayı yok (DB'de verisi kalmamış bitmemiş saat yok).

  monitor_worker.archive_stats → failed_count=0, recovery_pending=0, lost_count=4
  ```
  `lost` satırlarının `error` alanı nedeni ve karantina yolunu taşıyor. Yeniden hash'lenenlerde
  "sha256 güncellendi (eski: <64 hane>)" yazıyor. Simülasyon satırları sonra dev DB'den silindi
  (`DELETE 285`; `archive_state` 0 satır, `segment_traffic` 220.201 satır, dokunulmadı).
- `/pr-review` çalıştırılmadı (kişisel repo; Teamfluencer kuralı geçerli değil).

### Faz 4b — Geri yükleme tatbikatı, tablo yedeği, B2 hata sınıfları
- **Branch / PR:** `faz-4b-arsiv-guvenligi` (`main` @ `0a0495a`'dan; ilk commit `7e5c4d9` yalnız plan Faz 5 notu) ·
  https://github.com/oguzhangkckc/python-traffic-prediction/pull/12
- **Kapsam:** plan 4.3'ün auth/kota kalıbı, 4.4, 4.5, 4.6. Kullanıcının 2026-12-18 talimatı plandaki kısa
  tarifin önüne geçer (özellikle kota → critical değil warning).
- **Yapılanlar:**
  - **Hata sınıflandırma (4.3 kalanı + 4.6)** — `src/infrastructure/rclone.py`:
    - `classify_rclone_error(stderr, returncode, *, listing_ok=None)` → `quota | auth | network |
      not_found | other`. Kota: "cap exceeded", `download_cap_exceeded`, `transaction_cap_exceeded`;
      gövdesiz 403 (`api error Forbidden: Forbidden`) + aynı remote'ta listeleme çalışıyor. Yetki: 401,
      `bad_auth_token`, `expired_auth_token`, `unauthorized`, `InvalidAccessKeyId`,
      `SignatureDoesNotMatch`; gövdesiz 403 + listeleme de reddediliyor. Çıplak 403 / metinli
      `AccessDenied` tek başına yetki sayılmaz.
    - İstek kimlikleri (RequestID/HostID) silinir, durum kodları yalnız "StatusCode: 403" / "(401 …" /
      "HTTP 404" bağlamında aranır: uploader'ın stats satırındaki "401 B" yetki sayılmaz.
    - `classify_failure(settings, exc, listing_path)`: yalnız gövdesiz 403'te aynı remote'ta hafif
      listeleme (`lsf --max-depth 1`, 30 sn) yapar. `classify_exception` istisna zincirini (RcloneError,
      CalledProcessError, TimeoutExpired) izler.
    - `copy_file` (copyto, 120 sn), `copy_dir`, `next_quota_reset`, `quota_resets_since`, `QUOTA_MESSAGE`.
    - `segment_forecast/ingest.rclone_copy_days` stderr'i yakalayıp `RcloneError` fırlatıyor (sınıflanabilsin).
  - **Devre kesici** — `b2_download_breaker.record_failure(error, kind)`: kota → yol bir sonraki 00:00 UTC'ye
    kadar kapanır + warning "B2 günlük kotası doldu" (QUOTA_MESSAGE); kota iki sıfırlamadan sonra da
    sürüyorsa critical (`b2dl:quota_since`). Yetki → 24 sa + critical (ops.md anahtar yenileme adımı).
    Ağ/diğer → eskisi gibi 2 ardışık hata → 24 sa + warning (ağda BTK ipucu). Nesne yok → sayılmaz.
    `open_reason()`. `ArchiveB2Fetcher` (backfill) hatayı sınıflayıp kaydediyor.
  - **b2_access** — `monitor_worker.probe_b2_access` hata sınıfını yazar (`upload_kind`, `download_kind`;
    yükleme listelemesinde gövdesiz 403 → yetki), kota başlangıcını (`quota_since`) önceki sonuçtan taşır.
    `monitor_checks.check_b2_access(probe, now)`: yetki → critical "B2 anahtarı reddedildi; anahtarı
    yenile: docs/ops.md …"; kota → warning "B2 günlük kotası doldu (00:00 UTC'de sıfırlanır; Caps &
    Alerts): …", 2 sıfırlamadan sonra critical; nesne yok → "B2'de beklenen nesne bulunamadı"; ağ/diğer →
    eski mesaj. `monitor:status.b2_access` artık `upload_kind`, `download_kind`, `download_closed_reason`.
  - **Arşiv turları** — `uploader._copy_with_retry`: kota/yetki hatası yeniden denenmez (`B2RejectedError`).
    `pipeline.archive_one_hour`: kota hatası `retry_count`'u artırmaz (`state.mark_failed(count_retry=False)`;
    `error` QUOTA_MESSAGE ile başlar). `archive_segment_traffic` ve `recover_archive` (`report.stopped`)
    kota/yetki hatasında turu durdurur, `monitor:b2_access`'i silip erişim kontrolünü bir sonraki monitor
    turuna öne çeker; kota → "skipped" sözlüğü (heartbeat ok), yetki → False.
  - **4.4 Geri yükleme tatbikatı** — `src/scripts/archive/restore_drill.py`, job `restore_drill` (her gün
    04:00 UTC, `_DAILY`; yalnız Pazar ya da önceki tur atlandıysa çalışır):
    - Aday: `archive_state` verified/cleaned + sha256'lı saatler (kurtarmayla yüklenenler dahil);
      10 günden eski cleaned saatler 4 kat ağırlıklı.
    - İndirme `ARCHIVE_DOWNLOAD_REMOTE`'tan `copy_file` (≤ 120 sn), `SEGFC_TMP_DIR` altında geçici dizin.
    - Kontrol: sha256 = archive_state; pyarrow baştan sona okuyor (iter_batches); satır sayısı
      archive_state (boşsa B2 `manifest.json`); exporter'ın 7 kolonu. Uyuşmazlık / nesne yok → tek critical.
    - Devre kesici açık ya da indirme kota/ağ hatası → "atlandı" (info), ertesi gün yeniden; 3 gün üst üste
      → `restore_drill_skipped` warning. Başarı devre kesiciyi sıfırlar.
    - `archive:restore_drill:last_ok`; monitor `restore_drill_stale` (8 gün; hiç başarı yoksa izlemenin
      başladığı `…:watch_since`'ten).
    - CLI `python -m src.scripts.archive.restore_drill [--hour …] [--dry-run]` (çıkış 0/1/2).
  - **4.5 Tablo yedeği** — `src/scripts/archive/metadata_backup.py`, `backup_schema_metadata` artık bunu çağırır:
    - `backups/YYYY-MM-DD/`: schema.sql (pg_dump), traffic_locations, tunnel_segments, model_registry,
      calendar_overrides, weather_data, traffic_measurements (yalnız tkm_segment) parquet (zstd, 50 bin
      satırlık parçalarla okunur), her dosyaya `.sha256` eşi (`checksum.write_sha256_sidecar`),
      `manifest.json` (satır, sha256, boyut, alembic sürümü). JSONB metin olarak saklanır.
    - Yükleme tek `upload_dir`, doğrulama tek listeleme (boyut + B2 SHA-1, `remote_matches_local`).
    - Geri yükleme CLI'ı (kullanıcı kararı): `metadata_backup restore --date … [--tables …] [--src …]
      [--dry-run]`: indirme remote'undan indirir, manifest + sha256 eşleri + satır sayılarını doğrular,
      `ON CONFLICT DO NOTHING` ile ekler (traffic_locations'ta yalnız yedekteki eşleme daha yeniyse eşleme
      kolonları güncellenir), DB'de olmayan kolon varsa reddeder, seri id'leri `setval` ile ileri alır.
      Yedekteki lokasyon id'leri DB'dekiyle çelişirse hiçbir tablo yazılmaz.
  - **Dokümanlar:** `docs/ops.md` (alarm tablosu: `b2_access` sınıfları, `restore_drill_stale`,
    `restore_drill_skipped`; tek seferlik olaylar; "B2 hata sınıfları", "Geri yükleme tatbikatı",
    "Tablo yedeği" + tahmini boyutlar + geri yükleme sırası; yükleme anahtarını yenileme), `.env.example`
    (Faz 4b notu, yeni değişken yok), `CLAUDE.md`, bu plan (4.3–4.6 işaretli).
- **Plandan sapmalar ve nedenleri:**
  - Yedek yeni önekte (`backups/YYYY-MM-DD/`), eski `metadata/year=…` ve `schema/` düzeni yerine
    (talimattaki tarihli ad). Eski nesnelere ve lifecycle'a dokunulmadı. Eski küçük tablo setindeki
    `tunnel_segments` yedekte tutuldu; `schema.sql` ve `manifest.json` aynı klasörde.
  - Kota hatası `retry_count`'u artırmaz ve arşiv turları kota/yetki hatasında durur: aksi halde 3 saatlik
    kota `archive_retry` critical'ı tetiklerdi (talimat: kota warning). Kota turunda job "skipped" döner
    (heartbeat ok); yetki turunda False.
  - `restore_drill` Pazar cron'u yerine her gün 04:00 çalışan ama yalnız Pazar ya da atlama sonrası iş yapan
    job: "ertesi gün tekrar dene" için gerekli.
  - Tatbikat uyuşmazlığı durumlu alarm değil, tek critical olay (`notify_event`); atlama ve bayatlık
    durumlu alarm (düzelince "Düzeldi").
  - Tatbikatta nesnenin B2'de olmaması "atlandı" değil uyuşmazlık (critical): verified görünen saatin
    nesnesi yoksa geri yükleme yapılamaz.
  - CLI tatbikatı devre kesiciye bakmaz ve alarm üretmez (elle niyet); sonucu Redis'e yazar.
  - Geri yükleme CLI'ı kullanıcı kararıyla eklendi; lokasyon id çelişkisi koruması benim eklemem
    (location_id kolonları id'ye bağlı, çelişkide sessizce yanlış lokasyona yazardı).
  - `/health` genişletilmedi; tatbikat zamanı `monitor:status.restore_drill_last_ok`'ta.
- **Yeni env değişkenleri:** yok (`.env.example`'a yalnız açıklama ve `SECRET_EXPIRY_B2_DOWNLOAD_KEY` örneği).
- **Migration'lar:** yok.
- **Test çıktısı:**
  - `pytest tests/unit -q` → `361 passed` (PR #11'de 295; yeni: test_b2_error_classes 40,
    test_restore_drill 14, test_metadata_backup 8, monitor testleri +4).
  - `pytest tests/integration -m integration` → `23 passed` (yeni 3: yedek → silme → geri yükleme turu
    JSONB/eşleme/setval/ikinci tur no-op, lokasyon id çelişkisi, tatbikat aday sorgusu).
    Entegrasyon sırasında bulunan hata düzeltildi: SQLAlchemy'nin asyncpg jsonb codec'i yazmada metin
    ister, dict değil (`metadata_backup._json_text`).
  - `ruff check --select F,E9,B` (değişen/yeni 24 .py dosyası) → `All checks passed!`
  - `python -m src.services.job_manager` → 20 job; eski 19 ad ve sıra aynı, sona `restore_drill` eklendi.
- **Kabul kriterleri kanıtı:**
  - *Kota 403'ü "B2 günlük kotası doldu" üretiyor:* `test_bodiless_403_with_working_listing_is_quota`
    (gerçek rclone + yerel remote listelemesi), `test_bodiless_403_with_failing_listing_is_auth`,
    `test_quota_closes_until_next_midnight_with_quota_message`,
    `test_probe_classifies_download_403_with_working_listing_as_quota`,
    `test_b2_access_quota_warns_with_quota_message_then_escalates` (monitor_system → Telegram metni
    "B2 günlük kotası doldu (00:00 UTC'de sıfırlanır; Caps & Alerts)"), `test_b2_access_check_by_error_class`
    → `6 passed`. Örnekler 2026-12-17'deki gerçek rclone v1.73.5 çıktıları.
  - *restore_drill Pi'de bir kez başarıyla çalışmış:* **Pi'de kullanıcı koşturacak** (komutlar aşağıda).
    Yerelde CLI, dev DB + yerel remote ile (B2'ye dokunmadan) denendi:
    ```
    dry-run: 2026-12-10 11:00 UTC (cleaned) indirilecekti ← …/segment_traffic_2026-12-10_11.parquet (sha256 fbaa349adde0…, satır 1500)   exit 0
    tatbikat başarılı: 2026-12-10 11:00 UTC (cleaned), 1500 satır (archive_state), 0.0 MB, 0.2 sn        exit 0
    tatbikat UYUŞMAZLIK: … sha256 tutmuyor: indirilen 4afeeddf3462…, archive_state fbaa349adde0…            exit 1
    tatbikat UYUŞMAZLIK: … B2'de nesne yok: …/segment_traffic_2026-12-10_11.parquet                        exit 1
    hata: 2026-12-10T12:00:00+00:00 archive_state'te verified/cleaned değil                                exit 2
    ```
    Geçici dizin her koşudan sonra boştu. Geri yükleme CLI'ı dev DB'den üretilen yerel yedekle:
    `restore --src … --dry-run` → 6 tablo "yedekte N satır, DB'de şu an N", `restore --tables
    calendar_overrides,traffic_measurements` → "9345 → 9345" (var olan satırlara dokunmadı).
- **Canlıya alırken yapılacak tek seferlik işler:** (migration yok; normal deploy)
  1. pg_dump sürümü sunucuyla uyumlu mu (sunucu pg16): `docker exec traffic_worker pg_dump --version` ≥ 16.
     Değilse yalnız `schema.sql` adımı hata verir (tablolar yine yedeklenir, job False döner).
  2. Tatbikat (kabul kriteri; tek dosya, birkaç MB B2 indirmesi):
     `docker exec traffic_worker python -m src.scripts.archive.restore_drill --dry-run`, sonra `--dry-run`'sız.
  3. Tablo yedeğini elle bir kez al ve geri okunduğunu doğrula:
     `docker exec traffic_worker python -c "import asyncio; from src.services.archive_worker import
     backup_schema_metadata as j; print(asyncio.run(j({})))"`, sonra
     `docker exec traffic_worker python -m src.scripts.archive.metadata_backup restore --date <bugün> --dry-run`.
  4. B2 erişim kontrolünü yenile: `docker exec traffic_redis redis-cli DEL monitor:b2_access`, 5 dk sonra
     `docker exec traffic_redis redis-cli GET monitor:status` → `b2_access` (`upload_kind`/`download_kind`
     null olmalı) ve `restore_drill_last_ok`.
  5. (İsteğe bağlı) B2 panelinde Caps & Alerts sınırlarına bak; yükleme anahtarına süre verildiyse
     `SECRET_EXPIRY_B2_UPLOAD_KEY`.
- **Açık kalan riskler:**
  - Gövdesiz 403'te kota/yetki ayrımı aynı turdaki listelemeye dayanır. S3, listeleme izni olmayan anahtarda
    eksik nesne için de 403 döner; bugünkü salt okunur anahtarda listeleme izni var (404 döner), izin
    politikası değişirse eksik nesne kota gibi görünebilir.
  - weather_data'nın prod boyutu tahmin; gerçek değer ilk yedeğin `manifest.json`'unda ve job logunda.
  - `archive_state` yedekte yok (geri yüklemede arşivleyici yalnız yeni saatleri işler; B2'deki eski saatler
    yerinde kalır). Model dosyaları yedekte yok (repo/imajla gelir).
  - Tatbikat haftada tek saat örnekler; tam doğrulama değildir. Yedekler B2'de birikir (koddan silinmez).
- `/pr-review` çalıştırılmadı (kişisel repo; Teamfluencer kuralı geçerli değil).

### Faz 5 — Lokasyon modellerinin otomatik yeniden eğitimi
- **Branch / PR:** `faz-5-yeniden-egitim` (PR #13 merge'ünden sonra `main` @ `47515b1`'e rebase) ·
  https://github.com/oguzhangkckc/python-traffic-prediction/pull/14
- **Kapsam:** plan 5.1–5.5 + Faz 5 başındaki eğitim verisi notu + kullanıcının 2026-12-18 ek şartları (model
  yedeği B2'de, eğitim verisinin kapsamı ve mevsim karşılaştırması, ilk eğitim raporu, takas kapısı dedektör
  profiline karşı) + model_registry eki (prod'da registry boş: aktif satır yoksa imajdaki model; ilk tur 12
  modeli `1.0.0` / `detector-2025` olarak kaydeder). İlk commit `5f828c8` Faz 4b takibi.
- **Yapılanlar:**
  - **Faz 4b takibi (`5f828c8`):** `archive_state` haftalık tablo yedeğinde (`metadata_backup`); geri
    yüklemede yalnız eksik saatler eklenir (`ON CONFLICT DO NOTHING`), var olan satıra dokunulmaz; sıra
    `traffic_locations` → … → `archive_state`. ops.md "Tablo yedeği" 6. adım.
  - **Migration 0020 (`47b037c`):** `model_registry` guard'lı `CREATE` (init.sql'siz zincir için) +
    `backup_verified_at` + lokasyon başına tek aktif kısmi unique index (`uq_model_registry_one_active`);
    `location_forecast_metrics` (PK date, location_id, horizon_hours, model_version). ORM karşılıkları.
    LightGBM adaptörü `holdout=0` ile tüm veriyle fit eder (erken durdurma ayrımı küçük veride son %20'yi
    eğitimden atıyordu).
  - **5.1 eğitim verisi** — `src/services/training_data.py`: `traffic_measurements` (`tkm_segment`)
    saatlik seri, Open-Meteo Archive hava (yerel → UTC, `SEGFC_TMP_DIR/weather_cache`, 21 gün sonra
    budanır), Faz 2 takvimi; özellikler canlıdaki `make_prediction_row` ile aynı (rolling t-1..t-W, eksik
    saat fe'nin mevsimsel ortalaması). Eğitim örneği: hedef + 6 lag ölçülmüş, iki rolling penceresi ≥ %75
    ölçülmüş; interpolasyon yok (kurtarılmış 3 saatlik günler ve kopuk lag'ler örnek olmaz).
    `train_model.py --source db` (varsayılan; `--version` verilmezse UTC zamanı, `--activate` olmadan
    registry'de pasif) ve `--source csv` (eski yol).
    Derin geçmiş: retrain turu `backfill_missing`'i `RETRAIN_HISTORY_START`'tan (2026-04-26) çağırır
    (15m → bin deposu → yerel arşiv → B2 ≤ `RETRAIN_B2_DAYS_PER_RUN` gün); saatlik job'un 10 günlük penceresi
    dışındaki günlerin `backfill:b2_tried` işareti 120 gün (`ArchiveB2Fetcher(old_day_ttl=…)`). Nisan–Temmuz
    bin deposu Pi'ye kopyalanınca bu günler depodan okunur.
  - **5.2 model deposu** — `src/services/model_store.py` (kökler MODELS_DIR → imajdaki `models_saved/`,
    dosya adları, `save_version` 4 dosya: model + özellik durumu + iki `.sha256`), `model_loader.py`
    (registry'deki aktif sürüm ya da aktif satır yoksa ilk kökteki en yeni dosya; cache dosya yoluna bağlı,
    sürüm değişince restart'sız yeniden yükler), `prediction_service.py` / `worker.py` / `dependencies.py`
    aktif sürümü `ModelRegistryRepository.active` ile okur. Compose: worker ve api'ye
    `MODELS_DIR=/var/lib/traffic-archive/models`, api'de volume `:ro`.
  - **5.3 job** — `src/services/backtest.py` (vektörize recursive backtest; `make_prediction_row`'la eşdeğerliği
    testli; `decide`), `src/services/retrain.py` (tur: backfill → dedektör şampiyonlarını kaydet → yön kapısı →
    lokasyon başına değerlendirme/terfi → sürüm budama → B2 yedeği → rapor), `src/services/model_worker.py`,
    `job_manager.py` (`retrain_location_models` Pazar 02:00, `max_silence` 8 gün, zaman aşımı 1 sa;
    `compute_forecast_metrics` her gün 05:15; ikisi de sona eklendi, eski adlar ve sıra aynı),
    `src/data/repositories/model_registry_repository.py`, CLI'lar `src/scripts/retrain_models.py`
    (`--dry-run --codes --report --no-backfill --notify`) ve `src/scripts/rollback_model.py`
    (`--location --to --list`). Model yedeği: terfi eden sürümün 4 dosyası
    `<ARCHIVE_B2_REMOTE>/models/<KOD>/<sürüm>/`'e geçici klasörden klasör kopyasıyla, listelemeden boyut +
    B2 SHA-1 doğrulaması; başarısızsa terfi olur + warning, `backup_verified_at` boş sürümler her tur
    yeniden denenir. Alarmlar: tur özeti info, lokasyon hatası / yedek sorunu warning olay, ilk başarısız tur
    warning, 2 tur üst üste `retrain_failed` critical.
  - **5.4 canlı doğruluk** — `src/services/forecast_metrics.py`: hedef saatin yerel günü, her (lokasyon,
    hedef, ufuk) için en son degraded olmayan tahmin (`DISTINCT ON`), son 7 gün her gün yeniden yazılır,
    bayat satır silinir; 7 günlük MAE > 1.25 × önceki 28 gün (n ≥ 72 / 168) → `forecast_mae:<KOD>` warning.
    Günlük özete dünkü 1/6/24 sa MAE'leri ve son Kartal/Kumkapı takas kontrolü (`location_swap:last`).
    Takas: `src/services/direction_profile.py` (`check_mapping_direction`'ın profil ölçütü, betik artık
    bunu kullanır) + commit'lenen referans `src/services/reference/detector_profiles_2025.json`
    (`--export-reference`). Retrain kapısı her turda dedektör profiline karşı; "takas şüphesi" çıkan çiftin
    iki yönünde de terfi yok. `check_direction_swaps`: çiftin bir yönünün aktif modeli `tkm_segment` ile
    eğitilmişse karar dedektör profilinden, değilse eskisi gibi 24 sa tahmininden.
  - **5.5** — süre ve tepe bellek her turun özetinde; ilk koşu `docs/reports/faz5_ilk_egitim.md`.
  - Belgeler: `docs/ops.md` "Lokasyon modelleri" (job'lar, haftalık tur, elle koşma, rollback, model
    dosyalarını B2'den geri yükleme, canlı doğruluk SQL'i) + alarm tablosu (`retrain_failed`,
    `forecast_mae:<KOD>`, `location_swap` güncel) + tek seferlik olaylar; `.env.example`; `CLAUDE.md`;
    plan 7.8 (PR #13 notu: `ARCHIVE_DOWNLOAD_REMOTE` boş ya da native b2 ise monitor warning).
- **Plandan sapmalar ve nedenleri:**
  - Yalnız LightGBM (`DEFAULT_MODEL`) yeniden eğitilir; prod'da kullanılan tek tür. Başka tür seçiliyse
    tur hata verir.
  - Backtest penceresi 14 gün (5.3'ün 7 günü yerine eğitim verisi notu); skor = (MAE1 + MAE24) / 2, %2 eşiği
    skora uygulanır; profil şartı iki ufukta ayrı ayrı "profilden düşük". Şampiyon skoru ≤ 0 ise terfi yok
    (bölme koruması).
  - Mevsim karşılaştırması genelleştirildi: (a) backtest öncesi son `RETRAIN_RECENT_DAYS` (90) gün — bugün
    "yalnız Kasım+" ile aynı aralık, zamanla kayar; (b) `RETRAIN_HISTORY_START`'tan beri (Nisan–Temmuz dahil).
    (b) (a)'dan fazla örnek getirmiyorsa denenmez; düşük skor seçilir (eşitlikte (a)). Sabit "Kasım+" tarihi
    birkaç ay sonra anlamını yitirirdi.
  - Mevsimsel profil tabanı (a) aralığının (yerel saat × haftanın günü) ortalaması; backtest'e sızmaz.
  - Rolling tanımı canlıyla aynı (t-1..t-W, eksik saat mevsimsel ortalama). CSV yolunun `prepare_dataframe`'i
    rolling'e o saati katıyor ve interpolasyon yapıyor (sızıntı); `--source csv`'ye dokunulmadı.
  - Backtest ve eğitimde hava Open-Meteo Archive (gerçekleşen); canlıda tahmin. Backtest bu yüzden canlıdan
    biraz iyimser.
  - Degraded tahminler (güven 0.3) canlı metriklere girmez: gerçek ölçüme dayanmayan tahmin modeli ölçmez.
  - Dedektör satırlarının `trained_at`'i 2025-12-01 (verinin sonu), kayıt anı değil: rollback listesi ve
    sıralama eğitim zamanına göre.
  - 5.3'ün "2 hafta üst üste başarısızlık critical"i: job haftalık, yani 2 ardışık başarısız tur.
  - Retrain, `MODELS_DIR` imajdaki `models_saved/`'e çözülüyorsa çalışmaz (dev'de modeller git'e girmesin;
    budama imajdaki dosyayı hiçbir zaman silmez).
  - Sürüm adı UTC `YYYY.MM.DD.HHMM`.
  - Takas kontrolünün kararı Faz 3b'deki gibi 24 sa tahmininden; yalnız yeniden eğitilmiş çiftte dedektör
    profiline geçer (plan 5.4 notu).
  - `pyproject.toml`: ruff `extend-immutable-calls = ["fastapi.Depends", "fastapi.Query"]` (ruff'ın FastAPI
    için önerdiği ayar; değişen `dependencies.py`'deki B008'ler `main`'de de vardı) ve `dependencies.py`'deki
    kullanılmayan `Path` import'u kaldırıldı.
- **Yeni env değişkenleri:** `RETRAIN_ENABLED`, `RETRAIN_HISTORY_START`, `RETRAIN_MIN_HISTORY_DAYS`,
  `RETRAIN_BACKTEST_DAYS`, `RETRAIN_RECENT_DAYS`, `RETRAIN_MIN_IMPROVEMENT`, `RETRAIN_MIN_SAMPLES`,
  `RETRAIN_KEEP_VERSIONS`, `RETRAIN_B2_DAYS_PER_RUN` (hepsi varsayılanlı, `.env.example`'da açıklamalı).
  `MODELS_DIR` prod'da compose'dan gelir.
- **Migration'lar:** 0020 (guard'lı, idempotent; dev DB `alembic_version=0020`, `backup_verified_at`,
  `location_forecast_metrics`, `uq_model_registry_one_active` doğrulandı).
- **Test çıktısı:**
  - `pytest tests/unit -q` → `406 passed` (`origin/main` 370; yeni: test_backtest 16, test_retrain 16,
    job_heartbeat +1, location_worker +1, monitor_worker +1, metadata_backup +1).
  - `pytest tests/integration -m integration` (`REDIS_PORT=6380`) → `29 passed` (yeni: test_retrain_integration 5
    — registry tek aktif + bekleyen yedekler, tam tur (terfi, kayıt, yedek, 4 haftada budama), dry-run hiçbir
    şey yazmaz, kısa geçmiş atlanır, metrikler en son degraded olmayan tahminden —, yeniden eğitilmiş çiftte
    takas kararı dedektör profilinden 1).
    Bulunan sorun: mevcut takas testi dev DB'deki aktif registry satırlarını görüyordu (gerçek dev koşusundan
    sonra KUMKAPI tkm kaynaklı) ve düşüyordu; test ön koşulunu kendisi kuruyor.
  - `ruff check --select F,E9,B` (`origin/main`a göre değişen/yeni 35 .py) → `All checks passed!`
  - `python -m src.services.job_manager` → 22 job; eski 20 ad ve sıra aynı, sona `retrain_location_models`,
    `compute_forecast_metrics`.
- **Kabul kriterleri kanıtı:**
  - *Şampiyon/challenger kararı doğru:* sahte modellerle `tests/unit/test_retrain.py` (belirgin iyi challenger
    terfi eder, %2 eşiği, profilden kötü challenger asla, takas şüphesi engeller, (b) ek örnek ister, dedektör
    şampiyonu bir kez kaydedilir, budama, yedek doğrulaması, alarm seviyeleri ve fail streak) ve
    `test_backtest.py` (`test_decide` şampiyonsuz lokasyon dahil, canlı `make_prediction_row`'la eşdeğerlik,
    pencere sınırları, örnek kuralı). Gerçek koşu
    (dev, gerçek TKM verisi, 2026-12-18 10:58 UTC): 12 şampiyon kaydedildi, 3 terfi (CAGLAYAN %7.0, FSM_AVRUPA
    %25.3, KUMKAPI %55.2), 9 şampiyon kaldı; tablo ve yorum `docs/reports/faz5_ilk_egitim.md`.
  - *Yeni sürüm restart olmadan:* aynı process (pid 61299) içinde:
    ```
    [KUMKAPI] model yüklendi: …/lightgbm_KUMKAPI_2026.12.18.1058.lgbm.joblib
    1) terfi sonrası → model_version 2026.12.18.1058, 1 sa 32.0 km/s
       [ayrı process] rollback_model → KUMKAPI: 2026.12.18.1058 → 1.0.0 aktif.
    [KUMKAPI] model sürümü değişti: lightgbm_KUMKAPI_2026.12.18.1058.lgbm.joblib → lightgbm_KUMKAPI_1.0.0.lgbm.joblib
    2) rollback sonrası, aynı process → model_version 1.0.0, 1 sa 56.29 km/s
       [ayrı process] rollback_model --to 2026.12.18.1058 → KUMKAPI: 1.0.0 → 2026.12.18.1058 aktif.
    3) ileri alma sonrası, aynı process → model_version 2026.12.18.1058, 1 sa 32.0 km/s
    ```
  - *Rollback çalışıyor:* yukarıdaki iki adım + `test_rollback_target_selection` (bir önceki, `--to`, dosyası
    olmayan sürüme dönmez).
  - *Metrik tablosu doluyor:* `compute_metrics` → `{'from': '2026-12-11', 'to': '2026-12-17', 'rows': 6,
    'removed': 0}` (dev'de tahmin seyrek; ör. `2026-12-16 D100_15TEMMUZ_AVRUPA 1 sa 1.0.0 n 2 MAE 0.53`),
    günlük özet satırı "Tahmin hatası (2026-12-16, MAE km/s, 1/6/24 sa)".
  - *Model dosyası geri yükleme:* `.sha256` eşleri `sha256sum -c` biçiminde (dev'de `shasum -a 256 -c` → OK).
    B2'ye yükleme dev'de yapılmadı (B2'ye dokunulmaz): ilk Pi turunda `backup_verified_at` dolmalı.
  - *Süre/bellek (5.5):* Mac'te 42.2 sn, tepe RSS ~400 MB; Pi değeri ilk turun Telegram özetinde.
- **Canlıya alırken yapılacak tek seferlik işler:** (migration 0020 deploy'da otomatik)
  1. Doğrula: `docker exec traffic_worker sh -c 'echo $MODELS_DIR'` ve aynısı `traffic_api` →
     `/var/lib/traffic-archive/models`; `docker exec traffic_timescaledb psql -U <kullanıcı> -d <db> -c
     "SELECT version_num FROM alembic_version"` → `0020`.
  2. Dry-run (DB'ye, model dizinine ve B2'ye yazmaz; yalnız hava önbelleği): `docker exec traffic_worker python -m src.scripts.retrain_models --dry-run
     --no-backfill`. Beklenen: lokasyon başına geçmiş gün sayısı; < 28 gün olan "atlandı".
  3. İlk gerçek tur: `docker exec traffic_worker python -m src.scripts.retrain_models --notify` (ya da Pazar
     02:00 UTC). Sonra `docker exec traffic_worker python -m src.scripts.rollback_model --location KUMKAPI --list`
     ve `SELECT l.code, r.version, r.is_active, r.backup_verified_at FROM model_registry r JOIN
     traffic_locations l ON l.id = r.location_id ORDER BY 1, r.trained_at` (terfi edenlerde
     `backup_verified_at` dolu olmalı). Sonucu `docs/reports/faz5_ilk_egitim.md`'ye ekle.
  4. Ertesi gün 05:15 UTC'den sonra `location_forecast_metrics` dolu olmalı (ops.md "Canlı doğruluk" SQL'i).
  5. Nisan–Temmuz bin deposu (B2 kotası artınca, Mac'te `ingest-b2 --from 2026-04-26 --to 2026-07-31`, ops.md
     "Bin deposunu Pi dışında üretip kopyalama"); kopyalamadan önce 2026-05-02 öncesi bir örnek günün
     okunduğu doğrulanmalı (aşağıda risk).
- **Açık kalan riskler:**
  - 2026-05-02 öncesi arşiv yapısı `ingest-b2` ile bir örnek günde doğrulanmadı (b2s3 indirmesi kullanıcı
    iznine bağlı). Kod `year=/month=/day=/hour=*/*.parquet` düzenini okur; farklıysa Nisan–Temmuz günleri
    boş/eksik çıkar, `store-status --incomplete` gösterir, (b) varyantı o zaman ek örnek getirmez.
  - Terfi şartı profilden kötü bir şampiyonu tutabiliyor: ilk koşuda 4 lokasyonda (CAGLAYAN_DONUS,
    KARTAL_DONUS, FSM_AVRUPA_DONUS, KUMKAPI_DONUS) challenger şampiyondan çok iyi ama profilden iyi değil.
    Kural plandaki gibi bırakıldı; seçenekler raporun "Açık soru" kısmında, karar kullanıcıda.
  - Challenger bugün ~13 günlük (277 örnek) eğitimle değerlendiriliyor; geçmiş uzadıkça kararlar değişebilir.
  - Backtest gerçekleşen havayla; canlı hava tahmininin hatası skorlara girmez.
  - Worker içinde "tepe bellek" process'in o ana kadarki en yüksek RSS'i (yalnız eğitim değil).
- `/pr-review` çalıştırılmadı (kişisel repo; Teamfluencer kuralı geçerli değil).

### Faz 5b — En iyi tahminci ve sızıntısız değerlendirme
- **Branch / PR:** `faz-5b-en-iyi-tahminci` (`main` @ `1c34789`'dan) ·
  https://github.com/oguzhangkckc/python-traffic-prediction/pull/15
- **Kapsam:** kullanıcının 2026-12-18 talimatının 1, 2, 3 maddeleri ve Pi'deki ilk tur ekinin 5, 6, 7 maddeleri.
  Ayrıca 2026-04-27 arşiv yapısının tek saatlik, salt okunur kontrolü (`docs/reports/faz5_ilk_egitim.md`).
- **Yapılanlar:**
  - **5b.1 sızıntı** — `retrain.evaluate_location`:
    - Tahminler tam pencerede bir kez üretilir. Skor iki kez alınır: tam pencere ve karar alt kümesi
      (`Window.subset`, başlangıç saati ≥ `eval_from`).
    - `eval_from = max(backtest başı, şampiyonun train_to'su)`.
    - Şampiyonun `train_to`'su yüklenen sürümün registry satırından (`champion_train_to`) gelir.
    - `Evaluation` yeni alanlar alır: `eval_from`, `decision_days`, `decision_origins`, `leak_free` ve
      `full` (tam pencere skorları).
    - Eşik `RETRAIN_MIN_DECISION_DAYS` (`RetrainSettings.min_decision_days`, varsayılan 6). Review'dan önce
      `retrain.py`'de sabit `MIN_DECISION_DAYS = 7` idi.
  - **5b.2 profil:**
    - `src/models/profile_model.py` (`ProfileTrafficModel`): 24 × 7 tablo; saat ve gün `hour_sin/cos` ile
      `dow_sin/cos`'tan, tatil `TATİL`'den çözülür.
    - Eğitim ve tahmin aynı eşlemeyi kullanır; tatil ya da arife → Pazar. Boş hücre genel ortalamayla dolar.
    - joblib ile kaydedilir: tablo, genel ortalama, sürüm ve `info` (train_from, train_to, gün, saat).
    - `model_store`:
      - `KIND_PROFILE`, `.profile.joblib` uzantısı; `artifact_name` / `find_version` / `save_version` türe göre.
      - `version_files` türden bağımsız: yedek ve budama profil dosyalarını da kapsar.
      - `features_path_for` profili tanır.
      - `version_of` türsüz çağrıldığında profil dosyasını görmez; böylece en yeni dosyaya düşüş profil seçmez.
      - `ActiveModel` `kind` ve `train_to` alanlarını alır.
    - `ModelRegistryRepository`: `RegistryVersion.kind` / `train_to` / `as_active`; `register` artefakt yolunu
      türe göre yazar.
    - `model_loader` profil uzantısında `ProfileTrafficModel` döndürür.
    - `backtest.decide_best` eski `decide` ve `profile_forecast`'ın yerini aldı; profil artık
      `recursive_forecast`'tan geçiyor.
    - `_retrain_one` terfi eden türü `save_version(..., family, kind)` ile yazar. `metrics` şu alanları taşır:
      `kind`, `backtest`, `backtest_full`, `champion_full`, `champion_kind`, `eval_from`, `decision_days`.
    - Rollback CLI'ı türü listeler ve dosyayı türüyle arar.
    - Migration 0021 `location_forecast_metrics` tablosuna `model_name` kolonunu ekler; günlük özet satırının
      sonunda tür görünür.
    - Telegram satırları:
      - `terfi → profil` / `terfi → model(a)`, `şampiyon[profil]`;
      - "karar N gün (… sonrası)" ve tam pencere skorları;
      - `B2 yedeği …` ve derin geçmiş satırı.
  - **5b.3 derin geçmiş:**
    - `rclone.list_paths`: `lsf -R --files-only --fast-list`, hash'siz.
    - `ArchiveB2Fetcher.can_fetch` derin günde (`old_day_ttl` verilmiş ve saatlik pencerenin dışında)
      günün klasörünü indirme remote'unda listeler ve `hour=HH/segment_traffic_*.parquet` sayısına bakar.
      - 20'den azsa: işaret `{"listed_hours", "skipped"}` ile 120 gün konur, `missing_days`'e yazılır,
        bütçeden düşmez.
      - Tur başına en çok 120 listeleme yapılır.
      - Listeleme hatasında indirme yine denenir.
    - `run_backfill` raporu `b2_missing_days` alanını taşır; özette "B2'de eksik gün N (ilk → son)".
  - **5b.5 parça günler** — `training_data.full_days_only`:
    - Eğitim örneği, lag/rolling girdisi, `fit_state` ve profil maskelenmiş seriden hesaplanır.
    - Backtest geçmişi ve hedefleri canlıdaki gibi maskesiz seriden alınır.
    - Eğitim aralığı ilk tam günün ilk saatinden başlar. Önceki parça günler ne (b) varyantını ne de ızgarayı
      kaydırır.
    - `train_model --source db` de aynı kuralı uygular.
  - **5b.6** — `decide_best` kuralları (PR #15 review'undan sonraki hali):
    - `_new_candidate`: challenger, profilden en az `min_improvement` iyiyse yeni aday, değilse profil.
      Biri ölçülemiyorsa diğeri.
    - Yeni aday şampiyondan en az `min_improvement` iyiyse terfi eder. Eşitlikte ya da yeni aday daha kötüyse
      şampiyon kalır ("şampiyon en iyi"); aradaki fark %2'den azsa "şampiyondan yeterince iyi değil".
    - Şampiyon ölçülemiyorsa yeni aday farksız alınır. Ölçülebilir yeni aday yoksa şampiyon kalır.
    - Takas şüphesi ve sızıntısız alt küme olmaması → karar yok.
    - Gerekçe metni yeni adayın neden seçildiğini de yazar, ör. "challenger 7.00 (…) profilden yalnız
      %1.0 iyi < %2 → profil".
  - **5b.7** — `backup_one(..., clock)` doğrulamadan hemen sonraki anı yazar; `_after_promotions` artık `now`
    almıyor.
  - Sağlamlık: `ModelRegistryRepository.register` NaN/Infinity skorları `null` yazar. Postgres jsonb `NaN`'ı
    reddeder (`invalid input syntax for type json`, dev'de doğrulandı); yeni `*_full` alanlarında
    ölçülemeyen bir skor terfi kaydını düşürürdü.
  - Belgeler:
    - `docs/ops.md` "Lokasyon modelleri": profil dosyası ve türü, tam gün kuralı, sızıntısız değerlendirme,
      karar kuralı, derin B2 listelemesi, yedek zamanı, özet, rollback ve `model_name`.
    - `docs/reports/faz5_ilk_egitim.md`: karar, Pi turu, arşiv kontrolü.
    - `CLAUDE.md`.
- **Plandan sapmalar ve nedenleri:**
  - **Registry'de profilin yeri:** profil satırı registry'de aile adıyla (`name = DEFAULT_MODEL`, `lightgbm`)
    durur; türü `metrics.kind` taşır, dosyası `lightgbm/lightgbm_<KOD>_<sürüm>.profile.joblib`.
    Nedeni: `uq_model_registry_one_active (name, location_id)` ayrı bir `name` ile iki aktif satıra izin verirdi.
    Faz 5 satırlarında `kind` yok, bunlar model sayılır.
  - **Profil ModelFactory'de değil:** `train_model --model` seçenekleri değişmedi. Profil yalnız retrain'de
    üretilir; elle eğitilmez ama rollback'le seçilebilir.
  - **Tatil günleri eğitimde de Pazar hücresine gider:** Pazar hücresi = Pazarlar ∪ tatil/arife günleri.
    Tatil Perşembesi Perşembe ortalamasını bozmaz. Yarım gün (`is_half_day`) ve Ramazan ayrı ele alınmaz;
    `is_holiday` ne diyorsa o.
  - **Profilin eğitim aralığı:**
    - Backtest'te (a) diliminin ölçülen tam gün saatleri; terfide (a) başından pencere sonuna.
    - `RETRAIN_MIN_SAMPLES` (168) saatten azsa profil aday olmaz.
    - Özellik durumu (`_features.joblib`) de yazılır; profil kullanmaz, düzen aynı kalsın diye var.
  - **Şampiyonun `train_to`'su bilinmiyorsa:** önce registry'deki `train_to`'ya bakılır. Yoksa sürüm adı
    (eğitim anı, `YYYY.MM.DD.HHMM`) üst sınır sayılır. detector-2025 ya da ayrıştırılamayan ad → tüm pencere.
  - **Sızıntısız aralık eşiği:** gün sayısı = `(son − max(backtest başı, train_to)) / 1 gün`. Haftalık turda
    bir önceki terfi tam 7.0 gün eder. İlk uygulama talimattaki 7'yi sabit tuttu: son ölçülen saat bir saat
    erken kalınca 6.96 gün olur, o lokasyonda bir hafta karar çıkmazdı. Review'da eşik
    `RETRAIN_MIN_DECISION_DAYS` ayarına çevrildi, varsayılan 6.
  - **Şampiyon yok ya da ölçülemiyor:** yeni aday farksız alınır, çünkü kalacak bir şampiyon yok.
  - **Madde 6, review'da değişti:** ilk uygulama talimatı harfiyen izliyordu ("kazanan profil dahil her
    adaydan %2 iyi"). Pi turunda bu kural kötü şampiyonu tuttu. Review'daki kural uygulandı: %2 farkı
    challenger ile profil arasında yeni adayı seçmek için, ayrıca yeni adayla şampiyon arasında aranır.
  - **Varyant seçimi:** (a) ile (b) arasındaki seçim de karar alt kümesindeki skorla yapılır.
  - **B2 listelemesi:**
    - İndirme remote'unda yapılır (prod'da `b2s3`, S3 ListObjects).
    - `lsjson --hash` yerine `lsf --fast-list` kullanılır: --fast-list'siz listeleme klasör başına ayrı
      Class C çağrısı yapar (gün başına ~25 yerine 1).
    - Yalnız retrain'in derin günlerinde; saatlik backfill'de listeleme yok.
    - `manifest.json` ve `.sha256` sayılmaz.
  - **`model_name` kolonu PK'ya girmedi:** bir sürüm tek türdür, satırda `max(model_name)` yazılır. Eski
    satırlar boş kalır; job son 7 günü her gün yeniden yazdığı için kendiliğinden dolar.
- **Yeni env değişkenleri:** `RETRAIN_MIN_DECISION_DAYS=6` (review'da; `.env.example`'da açıklamalı, sır yok).
  `.env.example`'daki `RETRAIN_MIN_IMPROVEMENT` açıklaması da yeni karar kuralına göre düzeltildi.
- **Migration'lar:**
  - 0021: `location_forecast_metrics.model_name VARCHAR(50)`, guard'lı; downgrade yalnız kolonu düşürür.
  - Dev DB `0020 → 0021`, `src.scripts.migrate` "Şema güncel."
- **Test çıktısı:**
  - `pytest tests/unit -q` → `436 passed` (review düzeltmelerinden önce 424). `main`'de 406; tek uyarı
    kütüphaneden: starlette testclient.
    Yeni ya da değişen testler:
    - `test_backtest`:
      - `test_full_days_only_drops_local_days_under_twenty_hours`;
      - `test_decide_best` (21 durum). Review'un dört durumu: (a) profil 8.60 / challenger 8.72 / şampiyon
        11.33 → profil; (b) challenger 3.645 / profil 3.765 / şampiyon 7.77 → challenger (fark %3.2);
        (c) yeni aday (challenger ya da profil) şampiyondan %1 iyi → şampiyon kalır; (d) challenger profilden
        %1 iyi → profil. Ayrıca eşitlik, iki yerde tam %2, takas, sızıntı, şampiyonsuz, tek ölçülebilir
        aday, ölçülebilir yeni aday yok, hiç ölçüm yok;
      - `test_profile_model_table_treats_holidays_as_sunday`;
      - `test_profile_model_live_path_equals_backtest_and_roundtrips` (canlı `make_prediction_row` ile
        backtest'in profil tahmini 1e-9 içinde eşit, 29 Ekim adımları Pazar hücresinden);
      - `test_window_subset_keeps_actuals_aligned`.
    - `test_retrain`:
      - `test_champion_scored_only_after_its_train_to` (train_to pencerenin ortasında: 9.0 gün, şampiyon
        yalnız sonrasında 6.0 MAE; tam pencere < 4; challenger ile profil aynı n);
      - `test_decision_needs_min_decision_days_of_leak_free_window` (6.0 gün karar verir; 5.9 ve 5.0 gün
        vermez, gerekçede "… 5.9 gün < 6)") ve `test_min_decision_days_defaults_to_six`;
      - `test_profile_chosen_over_close_challenger_and_replaces_bad_champion` (challenger profilden %1 iyi,
        şampiyon 2× kötü → profil terfi eder, son model profil türünde; ilk haliyle şampiyon kalıyordu);
      - `test_profile_promoted_when_best_by_margin`;
      - `test_partial_days_change_neither_decision_nor_scores` (gap günlerine 3 saatlik kurtarılmış saatler ve
        ilk tam günden önce 99 km/s'lik parça günler: `asdict(Evaluation)` ve son modelin ağırlıkları bire bir
        aynı; maskesiz `fit_state` farklı);
      - `test_champion_train_to_from_registry_or_version_name`;
      - `test_loader_returns_profile_kind_and_newest_fallback_ignores_profiles`;
      - yedek zamanı ve profil yedeği; özet satırları.
    - `test_location_worker` (+2): derin gün listelemesi (3 ve 19 saat → atla; 24 → indir; hata → indir;
      saatlik pencerede listeleme yok) ve tur başına sınır.
    - `test_rclone` (+1): `list_paths` `--fast-list` ile ve hash'siz.
  - `pytest tests/integration -m integration` (`REDIS_PORT=6380`) → `30 passed`:
    - Tam tur artık her hafta yeni veri ekliyor; şampiyon önceki turun modeli, karar 7.0 gün.
    - Yeni `test_profile_promoted_served_by_loader_and_judged_leak_free_next_week`: profil terfi eder,
      artefakt yolu `.profile.joblib`, B2'ye 4 profil dosyası gider, gerçek `model_loader`
      `ProfileTrafficModel` döndürür; ertesi hafta `şampiyon[profil]` 7.0 günde değerlendirilir.
    - Metrik testi `model_name = profile` ve özet satırında türü doğruluyor.
  - `ruff check --select F,E9,B` (`origin/main`'e göre değişen ya da yeni 20 .py) → `All checks passed!`
  - `python -m src.services.job_manager` → 22 job, adlar ve sıra aynı.
- **Kabul kriterleri kanıtı:**
  - **Sızıntı ve tam gün testleri** yukarıda.
  - **Dev'de gerçek LightGBM'le dry-run** (2026-12-18 12:09 UTC, `--no-backfill`):
    - Kapsam: 12 lokasyon, dev verisi 2026-11-14 → 12-16; 0.6 dk, tepe bellek 343 MB.
    - 7 "terfi ederdi → profil", 5 "şampiyon kaldı".
    - Dev'de Faz 5 koşusunun terfi ettirdiği 3 şampiyon (CAGLAYAN, FSM_AVRUPA, KUMKAPI) bu pencerenin
      tamamını eğitimde görmüştü. Hepsi "şampiyon sızıntısız değerlendirilemedi (… 0.0 gün < 7)" ile kaldı.
    - Tam pencere skorları sızıntının büyüklüğünü gösteriyor:
      | Lokasyon | Şampiyon (in-sample) | Challenger | Profil |
      |---|---|---|---|
      | FSM_AVRUPA | 0.9/3.0 | 7.4/7.9 | 7.9/7.9 |
      | KUMKAPI | 0.6/1.4 | 3.7/3.8 | 3.9/3.7 |
      | CAGLAYAN | 1.5/4.8 | 11.2/11.9 | 11.3/11.4 |
    - Dedektör şampiyonlu 9 lokasyondan 7'sinde profil terfi ederdi, ör. KUMKAPI_DONUS: profil 1.13/1.15,
      challenger 1.65/1.42, şampiyon 4.61/4.56. D100_15TEMMUZ_AVRUPA_DONUS ve D100_KOZYATAGI_DONUS'ta şampiyon
      en iyiydi.
    - Review düzeltmesinden sonra aynı rapordaki skorlar yeni `decide_best`'ten geçirildi (skorlar karar
      kuralından bağımsız): 12 kararın 12'si aynı. Bu veride challenger ile profilin %2 içinde olduğu ve
      ikisinin de şampiyonu geçtiği bir lokasyon yok.
    - Aynı veride Faz 5 koşusu (10:55 UTC) da profili 12 lokasyonun 9'unda challenger'dan iyi ölçmüştü.
      Profil öne çıkışı yeni kuralın yarattığı bir şey değil; eski kural profili sunamıyordu.
  - **Tam gün kuralının dev'deki etkisi:**
    - Yerel 11-14 (10 saat) ve son yerel gün (3 saat) eğitimden düştü.
    - (a) örnekleri 277 → 267 (KUMKAPI 265 → 217: birkaç parça günü var).
    - Challenger skorları ±0.5 km/s oynadı.
- **Canlıya alırken yapılacak tek seferlik işler:** migration 0021 deploy'da otomatik.
  1. `SELECT version_num FROM alembic_version` → `0021`; `\d location_forecast_metrics` → `model_name`.
  2. Dry-run: `docker exec traffic_worker python -m src.scripts.retrain_models --dry-run --no-backfill --report
     /var/lib/traffic-archive/tmp/retrain_dry_5b.json`. Beklenen:
     - CAGLAYAN ve FSM_AVRUPA (18 Aralık terfileri, `train_to` ≈ 18 Aralık): bugün "şampiyon sızıntısız
       değerlendirilemedi (… gün < 6)".
     - Diğerlerinde "terfi ederdi → profil" ya da "→ model(a)" ya da "şampiyon kaldı".
     - Dry-run DB'ye, model dizinine ve B2'ye yazmaz.
  3. Gerçek tur 27 Aralık 02:00 UTC'de kendiliğinden koşar.
     - 20 Aralık turu eski kodla koşarsa o turun terfileri 27 Aralık'ta tam ~7 günle değerlendirilir. 18 Aralık
       terfileri 20'sinde yenilenmediyse ~8.6 günle değerlendirilir.
     - Telegram özetinde "Derin geçmiş: … B2'de eksik gün N (2026-08-11 → 2026-11-13 …)" görünmeli.
  4. Tur sonrası:
     - `SELECT l.code, r.version, r.is_active, r.metrics->>'kind', r.metrics->>'train_to', r.backup_verified_at,
       r.artifact_path FROM model_registry r JOIN traffic_locations l ON l.id = r.location_id ORDER BY 1,
       r.trained_at`.
     - Profil terfilerinde `kind = profile` ve `.profile.joblib` görünmeli. `backup_verified_at` yükleme
       doğrulamasının anı olmalı, turun başlangıcı değil.
     - `rollback_model --location <KOD> --list` tür sütununu göstermeli.
     - B2'de profil sürümü: `rclone lsf -R b2s3:traffic-archive/models/<KOD>/<sürüm>/`.
  5. Ertesi gün 05:15 UTC'den sonra:
     - `SELECT date, location_id, horizon_hours, model_version, model_name, n FROM location_forecast_metrics
       WHERE date > current_date - 3` → `model_name` dolu olmalı.
     - Günlük özet satırının sonunda tür görünmeli.
- **Açık kalan riskler:**
  - **İlk sızıntısız turda çok sayıda profil terfisi beklenir:** dev'de 9 lokasyonun 7'si.
    - Profil canlıda son ölçümü kullanmaz: 1 sa tahmini 24 sa kadar kaba.
    - Dev'de LightGBM ~12 günlük (~270 örnek) eğitimle çoğu lokasyonda 1 sa'te bile profilin gerisinde. Bu, 1200 ağaç ×
      derinlik 8 ile küçük veride aşırı uyum gibi görünüyor.
    - Geçmiş uzadıkça (Nisan–Temmuz bin deposu, haftalar) model ancak profilden de %2 iyi olunca geri gelir.
    - Küçük veri için hiperparametre ayarı bu fazda yapılmadı.
  - **Hafta aralığı tam 7.0 gün:** eşik 6 olduğu için son ölçümdeki birkaç saatlik kayma kararı ertelemez.
    Hafta içinde elle koşulan bir turun terfisi ertesi Pazar 6 günü doldurmayabilir; o lokasyon bir hafta
    bekler.
  - **20 Aralık turu eski kodla koşar:** in-sample şampiyonla karar verir. 27 Aralık turu bunu düzeltir.
  - **B2 listesi yalnız dosya sayısına bakar:** ≥ 20 saat dosyası olan ama bozuk gün yine indirilir; bu durumu
    `ingest` raporlar.
  - **Profil hava ve son ölçüm görmez:** yağışlı ya da olağandışı günlerde model daha iyi olabilir. Karar
    14 günlük ortalamaya bakar.
- `/pr-review` çalıştırılmadı (kişisel repo; Teamfluencer kuralı geçerli değil).

### Faz 6a — Segment tahmini canlı (Redis + API)
- **Branch / PR:** `faz-6a-segment-tahmin` (`main` @ `64dca16`'dan) ·
  https://github.com/oguzhangkckc/python-traffic-prediction/pull/18
- **Kapsam:**
  - Plan maddeleri 6.1, 6.2, 6.3, 6.4 ve 6.7; frontend (6.5) ve aylık trainer (6.6) yok.
  - Faz 5/5b'den taşınan 9 şart (kullanıcının 2026-12-21 talimatı).
  - 7.3 (Redis volatile-lru) bu fazda yapıldı.
- **Yapılanlar:**
  - **Veri ve parça günler (şart 1):**
    - `train` baştaki ve sondaki < 20 saatli UTC günleri kırpar, aradakileri maskeler (hız NaN, sınıf 0,
      `origin_ok=False`). Bu günler ne eğitim/doğrulama/test origin'i ne profil girdisi olur.
    - `TrainConfig.min_day_hours = 20`, CLI `--min-day-hours`. `refresh_profile` aynı kuralı uygular.
    - Meta'ya yazılan alanlar: `excluded_days`, `train_start`, `train_days`, `train_origin_days`,
      `min_history_days`.
    - `load_panel` depoyu gün gün okur; bellek panel + tek gündür (`empty_panel` / `fill_panel`).
  - **Baseline ve sunum seçimi (şart 2):**
    - Backtest her ufukta model, persistence ve profil ölçer.
    - Profil takviminde resmi tatil ∪ dini arife (`holiday_calendar.is_holiday`, 28 Ekim hariç) ∪
      `SEGFC_EXTRA_HOLIDAYS` → dow 6 (Pazar).
    - `select_serving`: model en iyi baseline'dan MAE'de en az %2 iyi değilse o ufukta baseline sunulur.
    - Seçim `meta.json` → `serving`'e yazılır. `SegmentForecaster.predict` ufka göre model / persistence /
      profil oranı üretir; persistence ve profil backtest'le aynı fonksiyonlardan geçer
      (`persistence_ratio`, `profile_ratio`, `model_ratio`).
    - Canlıda seçim `/segments/forecast/meta` → `serving` / `served`'da ve her ufuk yanıtında `served`'da.
    - Booster'lar ilk kullanımda yüklenir (`BoosterSet`): baseline sunulan ufkun modeli belleğe girmez.
  - **Rapor (şart 3):** `format_report` şunları yazar:
    - MAE, kazanç ve sunulan tahminci;
    - model / persistence / profil için sınıf doğruluğu ve makro-F1;
    - yoğun saat kırılımı (hafta içi 07–10 ve 17–20 TR; tatil/arife dow 6 olduğu için dışarıda);
    - serbest akış (gerçek sınıf 1–2) / yoğun (3–4) MAE'si ve yoğun payı;
    - tarihler, gün sayıları, çıkarılan günler, segment sayısı, süre, tepe RSS.
  - **Job'lar (6.3):**
    - `generate_segment_forecasts` (:03/:18/:33/:48, max_silence 45 dk), `evaluate_segment_forecasts`
      (:52, 3 sa), `refresh_segment_profile` (Pazartesi 02:40, 8 gün, timeout 30 dk).
    - Kuyruktan `segment_forecast_startup` (açılış +2 dk) ve `backup_segment_artifact`.
    - `export_daily_segment_bins` Faz 3a'dan beri bağlı. Toplam 25 cron job.
    - Artefakt yoksa job'lar sessizce atlar (şart 7).
  - **Panel ve bellek (şart 4):**
    - Panel worker'da tutulur. Geçmiş günler bin deposundan, bugün ve depoda olmayan saatler
      `segment_traffic_15m`'den gelir; DB sorguları 2 saatlik parçalar halinde.
    - Her tur son 8 bin (2 sa) 15m'den yenilenir; 6 saatte bir, segment listesi değişince ya da boşlukta tam
      yüklenir.
    - Model yükleme lazy ve önbellekli (sürüm + profil mtime). `predict` thread'de, kilitli (önceki tur
      sürüyorsa atlar).
    - Profil yenileme 500 segmentlik parçalarla. Worker'a `ARROW_DEFAULT_MEMORY_POOL=system` eklendi
      (aşağıda ölçüm).
  - **Redis (şart 5):**
    - Bütün `segfc:*` anahtarları TTL'li. `segfc:seg` geçici anahtara parça parça (2000 alan) yazılıp RENAME
      edilir (TTL taşınır, okuyucu boş hash görmez).
    - Compose: `maxmemory 512mb`, `volatile-lru`, Redis `mem_limit` 384m → 768m.
    - Monitor `redis_memory`: `used_memory` > %70 → warning; `monitor:status` → `redis_used_pct`.
  - **Canlı doğruluk (şart 6):**
    - `segment_forecast_metrics` saat × ufuk tek satır (`target_bin` = saat başı); persistence aynı
      segmentlerde origin bin'inin gerçek hızı. Segment başına satır yok.
    - 90 günden eskisi her turda silinir. Migration 0022 kolonları ekler: `served`, `macro_f1`, `jam_n`,
      `jam_mae_kmh`, `persistence_jam_mae_kmh`.
  - **Monitor (şart 7):** `segfc_model` → "Segment tahmin modeli yok" warning; `monitor:status` →
    `segfc_version`.
  - **Artefakt ve yedek (şart 8):**
    - Her sürümde `manifest.json` (dosya başına boyut + sha256). Profil yenilenince manifest güncellenir.
    - `cli verify-artifact` / `cli activate` (doğrularsa `LATEST` atomik).
    - `backup_segment_artifact`, `model_store.backup_version` → `upload_dir` ile yükleme remote'una
      `models/segment/<sürüm>/` yükler.
    - Sıra: önce yerel manifest, sonra listelemeden boyut + B2 SHA-1. Staging volume'de (artefakt kökü).
    - Doğrulanınca `b2_backup.json` yazılır. Hata `segfc_backup` warning'i verir; deneme 6 saatte en çok bir
      kez.
  - **API (6.4):** `src/api/v1/routes/segment_forecast.py`:
    - `?horizon=` → ham JSON; yoksa 404, desteklenmeyen ufuk 422.
    - `/meta`, `/segment/{id}`.
    - `/metrics?hours=` (1–2160) → n-ağırlıklı MAE / sınıf doğruluğu / makro-F1 / persistence / yoğun dilim
      ve `backtest`.
    - Redis hatası 503.
  - **6.7:**
    - Her job dev DB + Redis'te çalıştı: aggregate, generate (tam + artımlı), startup, evaluate, export,
      profil, yedek ve API.
    - `_AGG_SQL` Faz 3a'da Postgres'e karşı doğrulanmıştı; burada yeniden koştu.
    - `_LivePanelCache` yeniden yazıldı. Redis pipeline hash'i parçalı yazıyor.
  - **Belgeler:**
    - `docs/ops.md`: yeni "Segment tahmini" ve "Redis belleği" bölümleri, alarm tablosu, bellek bütçesi.
    - `.env.example`, `CLAUDE.md`, bu plan (6.1–6.4, 6.7, 7.3 işaretli; 6.6'ya Pi notu).
    - `segment_forecast.patch` silindi (commit'te değildi).
- **İlk eğitim (6.1):**
  - Komut: `train --store segment_bins --geometry segfc_models/segment_geometry.json --threads 6`. Mac'te,
    diğer işlerle sırayla.
  - Bin deposu: `b2s3` ile salt okunur `ingest-b2 --from 2026-12-17 --to 2026-12-20` (izinli 4 gün; 4.629.141
    satır, eksik saat yok). Önceki günler yerel depodan.
  - 2026-11-14 (13 saat) parça gün olarak çıkarıldı; 11-10 → 11-13 yerel depoda hiç yok.
  - Eğitim 22 gün (ilk 7 gün yalnız profil geçmişi, örnekler 15 günden), doğrulama 7, test 7 gün.
  - Kaynak tüketimi: süre 19,4 dk, tepe RSS 3378 MB (`/usr/bin/time`: maximum resident 3,54 GB), artefakt
    76 MB.
  - Geometri dev DB'den (13.534 segment). Panelin 14.246 segmentinden 13.200'ünün geometrisi var; kalan
    1.046 segmentte komşuluk özellikleri boş, uzunluk NaN (log: "Graf: 13200/14246 segmentin geometrisi var").
  - Eğitimden sonra `format_report`'a 5. sınıf notu eklendi. `report.md` aynı `meta.json`'dan yeniden
    üretildi; manifest güncel, model aynı.

`report.md` (aynen; başlıklar plan yapısına uysun diye üç seviye aşağıda):

#### Segment Trafik Tahmini — Backtest Raporu

- Model sürümü: `v20261221_1122`
- Veri: 2026-11-15 → 2026-12-20 (UTC günleri) · 14246 segment · panel kapsaması %84.5
- Eğitim: 2026-11-15 → 2026-12-06 — 22 gün; ilk 7 gün yalnız profil geçmişi, eğitim örnekleri 15 günden (hedefi doğrulamadan önce biten origin'ler)
- Doğrulama (erken durdurma): 2026-12-07 → 2026-12-13 · test: 2026-12-14 → 2026-12-20 (eğitimde görülmedi)
- Çıkarılan parça günler (< 20 saat; eğitim, profil ve backtest dışı): 2026-11-14 (13 saat)
- Üretim modeli: aynı ayarlarla tüm veriyle yeniden eğitildi (test iterasyon sayısı × 1,1)
- Süre: 19.4 dk · tepe bellek (RSS): 3378 MB · hava özelliği: yok
- Bin: 15 dk · ufuklar: 15 dk, 30 dk, 1 sa, 2 sa, 3 sa, 6 sa, 12 sa, 24 sa
- Sunum kuralı: model, en iyi baseline'dan MAE'de en az %2 iyi değilse o ufukta baseline sunulur (seçim artefakt meta'sında, `/segments/forecast/meta` → `serving`).

##### Ufuk bazında MAE (km/s, test dönemi)

| Ufuk | Model | Persistence | Profil | Model kazancı* | Sunulan |
|---|---|---|---|---|---|
| 15 dk | 2.77 | 3.00 | 3.79 | %7.7 | model |
| 30 dk | 3.38 | 4.31 | 3.78 | %10.8 | model |
| 1 sa | 3.52 | 4.96 | 3.79 | %6.9 | model |
| 2 sa | 3.60 | 5.63 | 3.78 | %4.7 | model |
| 3 sa | 3.64 | 6.22 | 3.78 | %3.7 | model |
| 6 sa | 3.70 | 7.44 | 3.79 | %2.6 | model |
| 12 sa | 3.76 | 8.41 | 3.82 | %1.5 | profil |
| 24 sa | 3.75 | 4.86 | 3.84 | %2.2 | model |

\* 1 − MAE_model / en iyi baseline MAE'si.

##### Sınıf doğruluğu ve makro-F1 (TKM sınıfı 1–4, test dönemi)

| Ufuk | Doğruluk model | Doğruluk persistence | Doğruluk profil | Makro-F1 model | Makro-F1 persistence | Makro-F1 profil |
|---|---|---|---|---|---|---|
| 15 dk | %81.0 | %79.6 | %76.3 | 0.737 | 0.732 | 0.676 |
| 30 dk | %78.0 | %73.2 | %76.3 | 0.692 | 0.651 | 0.675 |
| 1 sa | %77.5 | %70.5 | %76.3 | 0.686 | 0.616 | 0.676 |
| 2 sa | %77.3 | %68.3 | %76.4 | 0.683 | 0.584 | 0.677 |
| 3 sa | %77.2 | %66.5 | %76.4 | 0.682 | 0.559 | 0.676 |
| 6 sa | %77.0 | %62.6 | %76.3 | 0.679 | 0.508 | 0.676 |
| 12 sa | %76.8 | %60.1 | %76.2 | 0.676 | 0.473 | 0.675 |
| 24 sa | %76.9 | %71.3 | %76.2 | 0.678 | 0.625 | 0.674 |

##### Yoğun saatler (hafta içi 07–10 ve 17–20, TR) — MAE km/s

| Ufuk | Model | Persistence | Profil | Örnek |
|---|---|---|---|---|
| 15 dk | 2.60 | 2.88 | 3.54 | 196.562 |
| 30 dk | 3.13 | 4.12 | 3.52 | 197.648 |
| 1 sa | 3.30 | 5.01 | 3.53 | 197.814 |
| 2 sa | 3.41 | 6.17 | 3.53 | 198.552 |
| 3 sa | 3.45 | 7.15 | 3.52 | 199.772 |
| 6 sa | 3.48 | 8.03 | 3.53 | 189.929 |
| 12 sa | 3.55 | 7.93 | 3.53 | 191.284 |
| 24 sa | 3.44 | 4.25 | 3.50 | 183.924 |

##### Serbest akış (gerçek sınıf 1–2) ve yoğun (gerçek sınıf 3–4) — MAE km/s

| Ufuk | Serbest model | Serbest persistence | Serbest profil | Yoğun model | Yoğun persistence | Yoğun profil | Yoğun payı |
|---|---|---|---|---|---|---|---|
| 15 dk | 2.80 | 2.96 | 3.80 | 2.75 | 3.04 | 3.79 | %55.4 |
| 30 dk | 3.38 | 4.14 | 3.79 | 3.37 | 4.45 | 3.78 | %55.5 |
| 1 sa | 3.52 | 4.73 | 3.79 | 3.53 | 5.15 | 3.79 | %55.5 |
| 2 sa | 3.63 | 5.36 | 3.78 | 3.57 | 5.84 | 3.78 | %55.6 |
| 3 sa | 3.70 | 5.96 | 3.79 | 3.60 | 6.42 | 3.77 | %55.6 |
| 6 sa | 3.77 | 7.22 | 3.78 | 3.64 | 7.62 | 3.80 | %55.6 |
| 12 sa | 3.91 | 8.20 | 3.84 | 3.64 | 8.57 | 3.80 | %55.4 |
| 24 sa | 3.92 | 4.85 | 3.86 | 3.62 | 4.87 | 3.82 | %55.4 |

MAE: ortalama mutlak hata (km/s, 15 dk'lık medyan hız). Persistence: origin bin'inin hızı (yoksa son 1 saatteki son değer, o da yoksa profil). Profil: son 56 günün haftalık profili (sızıntısız, blok blok).
Sınıf: TKM yoğunluk sınıfı (1 Açık · 2 Akıcı · 3 Yoğun · 4 Çok Yoğun); tahmin edilen hız segmentin öğrenilmiş eşikleriyle sınıfa çevrilir. Makro-F1: sınıf başına F1'in ortalaması (az görülen yoğun sınıflar doğrulukta kaybolmasın diye). TKM nadiren 5. sınıf da döndürür: model en çok 4 tahmin eder, 5 doğrulukta yanlış, makro-F1'de yok, yoğun kırılımında yoğun sayılır.
Hız→sınıf eşlemesinin üst sınırı (gerçek hız ile): %92.6 sınıf doğruluğu.

- **Plandan sapmalar ve nedenleri:**
  - **Panel worker'da tutulur:** plan her turda 7 günlük paneli bin deposundan okumayı öngörüyordu.
    - Her tur yalnız son 8 bin (2 sa) `segment_traffic_15m`'den yenilenir.
    - Tam yükleme 6 saatte bir, segment listesi değişince ya da boşlukta yapılır.
    - Nedeni: tam yükleme her 15 dk'da parquet okuması ve pyarrow havuzu demekti. Artımlı tur Linux'ta ~1 sn.
    - Bedeli: 2 saatten eski geç gelen veri en geç bir sonraki tam yüklemede (≤ 6 sa) panele girer.
  - **`segment_forecast_metrics` saatlik:** her 15 dk origin'i yerine saat × ufuk tek satır (`target_bin` saat
    başı); turdaki dört origin birleşir. Boyut ~3,7 MB / 90 gün (şart 6).
  - **Migration 0022 fazladan kolon ekler:** `served`, `macro_f1`, `jam_n`, `jam_mae_kmh`,
    `persistence_jam_mae_kmh`. Amaç: canlı ölçüm backtest raporundaki kırılımlarla karşılaştırılabilsin.
    Hepsi `ADD COLUMN IF NOT EXISTS`, nullable; eski satırlar NULL kalır.
  - **Açılış turu +2 dk ertelenir (`segment_forecast_startup`):** `on_startup`'ı bloklamaz, açılıştaki
    catch-up job'larıyla aynı anda belleğe binmez.
  - **predict thread'de, kilitli:** ARQ event loop'u ~1 sn bloklanmasın diye `asyncio.to_thread`. Önceki tur
    sürüyorsa yeni tur atlar ("önceki tur sürüyor"); turlar üst üste binip bellek ikiye katlanmaz.
  - **Yedek staging'i volume'de:** `backup_version(..., staging_root=artefakt kökü)`. Konteynerin `/tmp`'si
    76 MB'lık kopyayı overlay'e yazardı.
  - **`ARROW_DEFAULT_MEMORY_POOL=system` (compose, worker):**
    - Şart 4'ün 1,2 GB kabulü varsayılan havuzla tutmuyordu: mimalloc parquet okumasından sonra ~230 MB
      tutuyor, job worker'a +625 MB kalıcı ekliyordu.
    - System havuzuyla +378 MB. Değişken pyarrow'un resmi ayarı (`jemalloc` / `mimalloc` / `system`).
  - **Profil yenileme 500 segmentlik parçalarla (`PROFILE_CHUNK_ROWS`):** modül varsayılanı 1500 tepe +635 MB
    veriyordu; 500'le +271 MB, süre 19,6 → 28 sn.
  - **Redis `mem_limit` 384m → 768m:** `maxmemory 512mb` değerinin üstünde AOF yeniden yazma fork'u ve
    parçalanma payı kalsın diye. Toplam sınır 6528 MiB; işletim sistemine ~1,4 GiB kalıyor
    (`docs/ops.md` "Bellek bütçesi").
  - **`SEGFC_GEOMETRY_PATH` yalnız eğitimde kullanılır:** inference artefakttaki `graph.npz`'i okur.
    Compose'daki yol 6c trainer'ı için şimdiden sabit.
  - **Makro-F1 sınıf 1–4 üzerinden:** TKM 5. sınıfı (%1,3) model üretmez; makro ortalamaya girseydi her
    tahminci için sabit bir 0 F1 eklerdi. Doğrulukta 5 yanlış sayılır, yoğun kırılımında yoğun.
  - **`report.md` eğitimden sonra yeniden üretildi:** yalnız 5. sınıf notu eklendi. Kaynak aynı `meta.json`,
    model dosyaları aynı; manifest güncellendi ve doğrulandı.
- **Bulgular (karar kullanıcıda):**
  - **volatile-lru kritik anahtarları korumaz:**
    - Şart 5'in öncülü, heartbeat / alarm durumu / indirme kesicisi / backfill işaretlerinin TTL'siz olduğu.
      Kodda hepsi TTL'li:
      - `job:last_ok/last_err:*` 30 gün;
      - `alert:state:*` 7 gün;
      - `b2dl:*` açık kalma süresi + 7 gün;
      - backfill işaretleri 6 sa – `BACKFILL_DAYS + 2` gün.
    - `volatile-lru` bunları da silebilir. Şu an tek koruma pay: 512 MB'a karşı ~36 MB segfc ve monitor'ün %70
      warning'i.
    - Seçenekler (bu PR'da yapılmadı):
      - (a) `volatile-ttl`: en kısa ömürlüyü atar, segfc:h:* önce gider;
      - (b) kritik anahtarları TTL'siz yazıp ayrı bir temizleyici;
      - (c) olduğu gibi bırakmak.
  - **TKM 5. sınıf ve 3. sınıfın anlamı:**
    - 12-15 → 12-19 bin'lerinde sınıf dağılımı:

      | Sınıf | Satır | Ortalama hız |
      |---|---|---|
      | 1 | 1,32 M | 56,8 km/s |
      | 2 | 1,19 M | 50,2 km/s |
      | 3 | 2,90 M | 25,7 km/s |
      | 4 | 0,29 M | 13,1 km/s |
      | 5 | 72 K | 9,1 km/s |

    - 3. sınıf gece de yaygın: 05:00 TR'de satırların %37'si (13,8 K / 37,7 K). TKM'de 3 "yoğun" değil, düşük
      hız limitli ya da sinyalli segmentlerin olağan hali gibi görünüyor.
    - Frontend'in `CONGESTION_LABELS` yalnız 1–4'ü tanır; 6b'de 5 için etiket gerekir.
  - **Serbest akış ile yoğun MAE'si yakın:**
    - Şart 3'teki beklentinin aksine genel MAE serbest akış saatleri yüzünden iyimser değil.
    - Yoğun pay %55, yoğun MAE'si serbest akışınkine eşit ya da biraz düşük (1 sa: 3,53 / 3,52).
    - Hata km/s cinsinden; yoğun segmentlerde hız düşük olduğu için göreli hata daha büyük.
- **Yeni env değişkenleri:** `.env`'e eklenecek bir şey yok.
  - Compose worker'a sabitlenenler:
    - `ARROW_DEFAULT_MEMORY_POOL=system`;
    - `SEGFC_ARTIFACTS_DIR=/var/lib/traffic-archive/segment_forecast/models`;
    - `SEGFC_BINS_DIR=/var/lib/traffic-archive/segment_bins`;
    - `SEGFC_GEOMETRY_PATH=/var/lib/traffic-archive/segment_forecast/segment_geometry.json`.
  - Redis: `--maxmemory 512mb --maxmemory-policy volatile-lru`, `mem_limit: 768m`.
  - `.env.example`'daki `SEGFC_*` açıklamaları güncellendi.
- **Migration 0022** (`0022_segment_forecast_metrics_hourly`): `segment_forecast_metrics`'e 5 nullable kolon,
  `src` import etmez.
  - Dev'de denendi: `upgrade head` → 0022; `downgrade 0021` → kolonlar düştü; `upgrade head` → geri geldi.
  - İkinci `python -m src.scripts.migrate` → "Şema güncel.".
  - Prod'da yalnız upgrade koşar.
- **Testler:**
  - `pytest tests/unit -q` → **504 passed**. Yeni dosya `tests/unit/test_segment_forecast_live.py` (29 test).
    Güncellenenler: `test_job_heartbeat`, `test_monitor_worker`, `test_location_worker`, `conftest`
    (FakeRedis `setex` / `hget` / `info`).
  - `pytest tests/integration -m integration` (dev compose, `REDIS_PORT=6380`) → **36 passed**. Yeni dosya
    `tests/integration/test_segment_forecast_integration.py` (6.7), DB transaction'ı geri alınır, Redis db 15:
    - sentetik eğitim;
    - `generate` tam → `aggregate_segment_bins` (ham satırdan) → `generate` artımlı;
    - `segment_forecast_startup`;
    - `evaluate` (DB'deki satırlardan n, 90 gün silme);
    - `export_daily_segment_bins` → `refresh_segment_profile` → `backup_segment_artifact` (rclone sahte);
    - API (httpx ASGITransport, 4 uç);
    - bütün `segfc:*` anahtarlarında TTL > 0, 3 run anahtarı.
  - `ruff check --select F,E9,B` değişen 22 .py dosyasında → All checks passed. Repo genelindeki E501/UP
    bulguları önceden vardı; `graph.py`'deki B905 değişmedi.
  - `python -m src.services.job_manager` → 25 cron job.
- **Kabul kanıtları:**
  - **Süre (şart 4, < 60 sn):** gerçek artefakt (14.246 segment × 8 ufuk), gerçek bin deposu.

    | Ortam | Tam yükleme turu | Artımlı tur |
    |---|---|---|
    | Mac, yerel | 3,4 sn (panel 0,9 + tahmin 2,2) | 1,2 sn |
    | Linux arm64 konteyner (`--memory 2560m`) | panel 2,5 sn | ~1,0 sn |

    Pi 5 ölçülmedi. 3–4 kat yavaş varsayımıyla tam ≤ ~10 sn, artımlı ≤ ~4 sn.
  - **Bellek (şart 4, toplam < 1,2 GB):**
    - Ortam: Linux arm64 konteyner, `--memory 2560m`, `MALLOC_ARENA_MAX=2`, gerçek artefakt.
    - Ölçülen: import sonrası RSS, 4 turdan sonra kalıcı RSS, tepe (VmHWM).

      | | Import | Kalıcı | Tepe | Job'un eklediği (kalıcı / tepe) |
      |---|---|---|---|---|
      | Varsayılan (mimalloc) havuz | 141 MB | 767 MB | 985 MB | +625 MB / +845 MB |
      | `ARROW_DEFAULT_MEMORY_POOL=system` | 141 MB | 519 MB | 665 MB | **+378 MB / +524 MB** |

    - Aşamalar (system havuzu): artefakt +100 MB, panel +86 MB (mimalloc'la +286 MB), 7 booster +125 MB,
      tahmin anında geçici +209 MB. Booster'lar lazy: 12 sa ufkunun modeli (profil sunuluyor) yüklenmez.
    - Worker boşta ~625 MB ile Pi'de tahmin: **~1,0 GB kalıcı, ~1,15 GB tepe** (< 1,2 GB).
    - Profil yenileme (haftada bir, 56 gün):

      | `chunk_rows` | Tepe ek | Süre |
      |---|---|---|
      | 1500 | +635 MB | 19,6 sn |
      | **500 (seçilen)** | +271 MB | 28 sn |
      | 3000 | HWM 1317 MB | 18,5 sn |

  - **Redis boyutu (şart 5, `MEMORY USAGE`, gerçek artefakt):**

    | Anahtar | Boyut | TTL |
    |---|---|---|
    | `segfc:h:{dk}` × 8 | 229.432 B her biri | 3600 sn |
    | `segfc:seg` | 2.183.040 B | 3600 sn |
    | `segfc:meta` | 5.176 B | 3600 sn |
    | `segfc:run:{origin}` | 327.760 B | 93.600 sn |

    - Kalıcı durumda (104 run anahtarı) **36,35 MB**, `maxmemory`'nin %7'si. `h60` JSON gövdesi 200 KB.
  - **Metrik tablosu (şart 6):** 90 gün = 8 × 24 × 90 = 17.280 satır. Geri alınan transaction'da ölçüldü:
    toplam 3,7 MB, heap 2,2 MB.
  - **API (gerçek artefakt, uvicorn + dev Redis):**
    - `GET /api/v1/segments/forecast?horizon=60` → 200, 204.890 B, 6,7 ms (gzip'le 62.864 B).
    - `?horizon=45` → 422; `horizon` yok → 422.
    - `/meta` → `serving` = 15–360 ve 1440 model, 720 profil.
    - `/segment/{id}` ve `/metrics?hours=24` → 200.
  - **Artefakt:** `verify-artifact --version v20261221_1122` → sorun yok; `activate` → `LATEST`.
    Boyut 76 MB.
- **Canlıya alırken yapılacak tek seferlik işler:** merge'den sonra deploy migration 0022'yi kendiliğinden
  koşar; Redis yeni ayarla yeniden oluşturulur.
  1. Şema ve Redis:
     ```bash
     docker exec traffic_timescaledb sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "SELECT version_num FROM alembic_version"'   # 0022
     docker exec traffic_redis redis-cli CONFIG GET maxmemory-policy   # volatile-lru
     docker exec traffic_redis redis-cli CONFIG GET maxmemory          # 536870912
     docker exec traffic_worker env | grep ARROW_DEFAULT_MEMORY_POOL   # system
     ```
  2. Artefaktı Pi'ye koyma (Mac'te repo kökünde, sonra Pi'de):
     ```bash
     scp -r segfc_models/v20261221_1122 <pi>:/tmp/                                              # Mac'te
     docker exec traffic_worker mkdir -p /var/lib/traffic-archive/segment_forecast/models        # Pi'de
     docker cp /tmp/v20261221_1122 traffic_worker:/var/lib/traffic-archive/segment_forecast/models/
     docker exec traffic_worker python -m src.segment_forecast.cli verify-artifact --version v20261221_1122
     docker exec traffic_worker python -m src.segment_forecast.cli activate --version v20261221_1122
     rm -rf /tmp/v20261221_1122
     ```
     - O ana kadar monitor `segfc_model` warning'i ("Segment tahmin modeli yok") beklenir.
     - Etkinleştirince worker bir sonraki turda (≤ 15 dk) restart'sız yükler; warning düzelir.
  3. Bin deposu (tam yükleme 7 gün okur; eksik günler 15m'den tamamlanır):
     ```bash
     docker exec traffic_worker python -m src.segment_forecast.cli store-status --store /var/lib/traffic-archive/segment_bins --from 2026-11-15 --incomplete
     ```
     - Eksik gün çoksa yerel depodan kopyalanabilir (`docs/ops.md` "Bin deposunu Pi dışında üretip kopyalama").
     - `date=2026-11-14` (13 saat, parça gün) kopyalanmaz.
  4. Geometri (isteğe bağlı, 6c trainer'ı için):
     ```bash
     docker exec traffic_worker mkdir -p /var/lib/traffic-archive/segment_forecast
     docker exec traffic_worker python -m src.segment_forecast.cli export-geometry --out /var/lib/traffic-archive/segment_forecast/segment_geometry.json
     ```
  5. Doğrulama:
     ```bash
     docker logs traffic_worker 2>&1 | grep -E "Segment tahmin modeli yüklendi|generate_segment_forecasts"   # toplam X s, RSS Y MB
     docker exec traffic_redis redis-cli TTL segfc:meta                                                     # ≤ 3600
     curl -s https://traffic.oguzhangokcekoca.com/api/v1/segments/forecast/meta
     curl -s -o /dev/null -w '%{http_code} %{size_download}\n' 'https://traffic.oguzhangokcekoca.com/api/v1/segments/forecast?horizon=60'
     docker stats --no-stream traffic_worker                                                                # < 1,2 GB
     ```
     - Kabul ölçütü: logda `toplam` < 60 sn. Pi süresi ve belleği bu PR'da ölçülmedi; ilk turların logu
       kanıttır.
  6. Bir saat sonra canlı doğruluk:
     ```sql
     SELECT horizon_min, served, sum(n) n, round((sum(n * mae_kmh) / sum(n))::numeric, 2) mae,
            round((sum(n * persistence_mae_kmh) / sum(n))::numeric, 2) persistence
     FROM segment_forecast_metrics WHERE target_bin > now() - interval '24 hours' GROUP BY 1, 2 ORDER BY 1;
     ```
  7. B2 yedeği: worker etkin sürümü kendiliğinden `models/segment/v20261221_1122/` altına yükler.
     ```bash
     docker exec traffic_worker cat /var/lib/traffic-archive/segment_forecast/models/v20261221_1122/b2_backup.json
     docker exec traffic_worker rclone lsf b2s3:traffic-archive/models/segment/v20261221_1122/
     ```
     Hata olursa `segfc_backup` warning'i gelir, 6 saat sonra yeniden denenir.
- **Açık kalan riskler:**
  - **Pi'de ölçülmedi:** süre ve bellek Linux arm64 konteynerde (Mac üzerinde) ölçüldü. İlk turların logu
    (`toplam`, `RSS`) ve `docker stats` kabulün asıl kanıtı.
  - **AOF büyümesi:** her tur ~4,3 MB yazar, günde ~0,4 GB. Redis AOF dosya boyutu ikiye katlanınca yeniden
    yazılır; diski `disk` kontrolü izler.
  - **Geç gelen veri:** 2 saatten eski bir bin sonradan dolarsa en geç 6 sa'teki tam yüklemede panele girer.
  - **Test haftasında tatil yok:** 12-14 → 12-20 arasında resmi tatil ya da arife yok. Tatil = Pazar kuralı
    backtest'te değil, yalnız birim testte doğrulandı.
  - **12 sa profil sunuluyor:** model %1,45 iyi, %2'nin altında. Geçmiş uzayınca (Nisan–Temmuz deposu) 6c
    trainer'ı yeniden karar verir.
  - **Model eskimesi:** 6c'ye kadar model elle yeniden eğitilmezse sabit. Profil haftalık yenilenir; canlı MAE
    `segment_forecast_metrics`'te izlenir.
  - **B2'ye otomatik yükleme Pi'den:** ilk etkinleştirmede 76 MB yüklenir (yükleme remote'u, B2 indirme kotasını
    tüketmez).
  - **Kritik Redis anahtarları:** yukarıdaki volatile-lru bulgusu, karar verilene kadar açık.
- `/pr-review` çalıştırılmadı (kişisel repo; Teamfluencer kuralı geçerli değil).

### Faz 6b — Frontend ufuk seçici, TKM sınıf anlamı, Redis tahliye alarmı
- **Branch / PR:** `faz-6b-frontend` (`main` @ `018da2c`'dan) · 
  https://github.com/oguzhangkckc/python-traffic-prediction/pull/19
- **Kapsam:**
  - Plan maddesi 6.5 ve kullanıcının 2026-12-21 Faz 6b talimatındaki 4 madde.
  - 6.6 (aylık trainer) yok. 7.3'e ek: tahliye alarmı, `redis_memory` %85 critical.
  - Migration yok, yeni env değişkeni yok.
- **Yapılanlar:**
  - **Ufuk seçici (madde 1, plan 6.5):** `frontend/src/components/TrafficMap.jsx`.
    - Canlı haritanın altında "Şimdi · +15 dk · +30 dk · +1 sa · +2 sa · +3 sa · +6 sa · +12 sa · +24 sa"
      (`role="group"`, `aria-pressed`). Mobilde menüde 3 sütunlu ızgara.
    - Seçilen ufkun `GET /segments/forecast?horizon=` yanıtı ufuk seçilince ve 5 dk'da bir alınır (worker 15
      dk'da bir üretir). Segment rengi ve popup tahmin sınıfından gelir. Popup'ta hedef saat, durum, hız
      tahmini ve tahminci var.
    - Bilgi şeridi: "Tahmin: HH:MM için · sürüm · son güncelleme HH:MM · tahminci: model / persistence /
      profil". Saatler Europe/Istanbul; hedef başka güne düşerse tarih eklenir ("22 Ara 03:45").
    - Tahmin yoksa canlıya düşer: 404'te "Bu ufukta güncel tahmin yok · canlı gösteriliyor", diğer hatalarda
      "Tahmin alınamadı · …", yüklenirken "Tahmin yükleniyor… · …".
    - Yenilemede aynı tur (aynı `issued_at`) gelirse state değişmez; GeoJSON yeniden kurulmaz, açık popup
      kapanmaz. Tarayıcıda yenileme 3 sn'ye kısaltılarak denendi: popup açıkken 3 yenileme oldu, popup açık
      kaldı.
    - "Tahmin Oluştur" (lokasyon tahmini) modunda seçici gizli; o mod değişmedi.
  - **Tek sınıf → renk / etiket kaynağı:** yeni `frontend/src/utils/congestion.js`.
    - Canlı harita, tahmin ufukları, lejant, popup'lar ve `ComparisonPage` yalnız buradan okur.
      `TrafficMap.jsx`'teki `CONGESTION_LABELS` / `congestionColor` / `densityColor` ve `ComparisonPage`'deki
      kopyalar silindi.
    - Lokasyon tahminlerinin yoğunluk endeksi (0–1) aynı ölçeğe `densityClass` ile çevrilir. Eşikler eskisiyle
      aynı: 0,25 / 0,5 / 0,75.
    - `frontend/src/api.js`: `fetchSegmentForecast(horizonMin)`; hata HTTP `status`'unu taşır.
  - **Sınıf 5, frontend (madde 3):** `congestion.js` 5'i tanır. Rengi en ağır sınıfınki (#dc2626), etiketi
    geçici olarak "5". Canlı harita 5'i artık "Veri yok" (gri) göstermiyor (ekran görüntüsü 5).
  - **Sınıf kümesi, model tarafı (madde 3):**
    - `fit_class_thresholds(..., n_classes)` 2–5 sınıf için eşik oturtur. `ratio_to_class` eşik sayısından
      bağımsız; yeni `classes_of(thresholds)`.
    - `TrainConfig.n_classes` (varsayılan 4), CLI `train --n-classes {4,5}`.
    - Artefakt `thr1..thrK` yazar. Okurken `thr\d+` kolonları numarasına göre sıralanır; eski artefakt
      (thr1–3) aynen okunur.
    - `meta.json` → `classes`: üretilebilen sınıflar. Makro-F1 yalnız bu sınıflar üzerinden hesaplanır:
      backtest, inference, canlı `segfc:run:*` ve `segment_forecast_metrics`.
    - `classes` alanı olmayan eski meta'da küme eşik sayısından çıkarılır. `segfc:meta` ve `/meta` de `classes`
      taşır.
    - Rapor başlığı "üretilebilen sınıflar 1–K"; K < 5 ise TKM 5. sınıfı notu eklenir.
    - Yoğun tanımı (≥ 3) ve `jam_*` adları değişmedi: madde 2 kararını bekliyor.
  - **Redis tahliye alarmı (madde 4):** `monitor_checks.check_redis_evictions`, `monitor_worker` →
    `redis_evictions`.
    - Her monitor turunda `INFO stats` → `evicted_keys` okunur; önceki değer `monitor:redis_evicted_keys`'te.
      Sayaç artmışsa critical "Redis anahtar sildi (eviction)"; mesajda artış ve toplam yazar.
    - İlk turda ya da sayaç küçülmüşse (Redis yeniden başladı) yalnız taban alınır.
    - `monitor:redis_evicted_keys` TTL'siz, çünkü `volatile-lru` TTL'siz anahtarı atmaz. TTL'li olsaydı
      tahliye tam bu anahtarı silip artışı gizleyebilirdi.
    - `redis_memory`: %70 warning olarak kalır, %85'te critical.
    - `monitor:status` → `redis_evicted_keys` (yanında `redis_used_pct`).
  - **Belgeler:**
    - `docs/ops.md`: alarm tablosunda `redis_memory` / `redis_eviction`, "Redis belleği" bölümü, segment
      tahmini bölümünde harita, `classes` ve 5. sınıf notları.
    - `CLAUDE.md`.
    - Bu plan: 6.5 işaretli, 6.6'ya 5. sınıf notu, 7.3'e ek.

- **TKM sınıf anlamı (madde 2). DUR: etiketler değiştirilmedi, karar kullanıcıda.**
  - **Veri:**
    - Bin deposu 2026-11-23 → 12-20 (28 UTC günü), 15 dk'lık bin'ler.
    - 32.455.742 satır (hız ve sınıf dolu), 14.351 segment.
    - Serbest akış: segmentin bu penceredeki hızlarının p90'ı (≥ 50 bin'i olan segmentler).
    - Tek seferlik DuckDB sorgusu, Mac'te.
  - **Sınıf başına:**

    | Sınıf | Pay | Medyan hız km/s (p10–p90) | Medyan hız / serbest akış (p10–p90) |
    |---|---|---|---|
    | 1 | %23,63 | 56 (27–89) | 0,967 (0,866–1,041) |
    | 2 | %20,97 | 46 (22–91) | 0,889 (0,763–1,019) |
    | 3 | %49,62 | 24 (15–40) | 0,739 (0,525–0,925) |
    | 4 | %4,64 | 13 (7–18) | 0,382 (0,222–0,552) |
    | 5 | %1,14 | 7 (4–19) | 0,182 (0,120–0,267) |

  - **Hız / serbest akış bandına göre (satır %):**

    | Sınıf | < 0,15 | 0,15–0,30 | 0,30–0,60 | ≥ 0,60 |
    |---|---|---|---|---|
    | 1 | 0,0 | 0,0 | 0,3 | 99,6 |
    | 2 | 0,0 | 0,0 | 0,7 | 99,3 |
    | 3 | 0,0 | 0,3 | 18,6 | 81,1 |
    | 4 | 0,8 | 26,8 | 67,6 | 4,8 |
    | 5 | 27,9 | 68,1 | 3,9 | 0,0 |

  - **TR saatine göre sınıf payı (%, satır):**

    | Saat | 1 | 2 | 3 | 4 | 5 | Satır |
    |---|---|---|---|---|---|---|
    | 00 | 30,2 | 23,2 | 44,4 | 1,6 | 0,56 | 1.272.596 |
    | 01 | 32,8 | 23,9 | 41,3 | 1,4 | 0,55 | 1.181.808 |
    | 02 | 35,6 | 24,5 | 37,8 | 1,4 | 0,67 | 1.066.816 |
    | 03 | 37,2 | 24,8 | 35,9 | 1,4 | 0,72 | 995.263 |
    | 04 | 37,8 | 25,2 | 35,1 | 1,2 | 0,69 | 985.338 |
    | 05 | 33,3 | 24,0 | 40,8 | 1,3 | 0,64 | 1.142.018 |
    | 06 | 27,4 | 22,5 | 48,0 | 1,6 | 0,54 | 1.341.480 |
    | 07 | 22,7 | 20,9 | 52,1 | 3,3 | 0,97 | 1.419.168 |
    | 08 | 20,5 | 18,6 | 52,6 | 6,5 | 1,70 | 1.469.289 |
    | 09 | 20,5 | 19,5 | 53,2 | 5,6 | 1,30 | 1.470.711 |
    | 10 | 21,3 | 20,9 | 52,7 | 4,1 | 0,94 | 1.461.174 |
    | 11 | 21,2 | 21,1 | 52,6 | 4,2 | 0,85 | 1.467.585 |
    | 12 | 20,8 | 20,8 | 52,7 | 4,8 | 0,88 | 1.472.923 |
    | 13 | 20,2 | 20,3 | 53,1 | 5,5 | 0,92 | 1.473.799 |
    | 14 | 18,8 | 19,6 | 53,5 | 6,8 | 1,22 | 1.482.294 |
    | 15 | 17,8 | 18,7 | 54,2 | 7,8 | 1,50 | 1.488.897 |
    | 16 | 16,9 | 17,8 | 54,4 | 9,0 | 1,90 | 1.488.667 |
    | 17 | 17,1 | 17,4 | 53,9 | 9,2 | 2,40 | 1.491.199 |
    | 18 | 16,4 | 17,3 | 54,2 | 9,5 | 2,64 | 1.483.210 |
    | 19 | 17,8 | 18,6 | 54,1 | 7,6 | 1,91 | 1.436.856 |
    | 20 | 21,6 | 21,2 | 51,9 | 4,3 | 1,00 | 1.372.361 |
    | 21 | 24,4 | 22,3 | 49,8 | 2,9 | 0,70 | 1.332.226 |
    | 22 | 25,5 | 22,6 | 48,8 | 2,4 | 0,66 | 1.346.028 |
    | 23 | 27,8 | 23,2 | 46,5 | 1,9 | 0,63 | 1.314.036 |

    Sınıf başına medyan hız saatten neredeyse bağımsız: 3 → 20–31, 4 → 10–13, 5 → 6–7 km/s.
  - **Gece hali:** her segmentin 03–05 TR'deki en sık sınıfı (≥ 20 bin'i olan segmentler):

    | Gece sınıfı | Segment | Pay | Gece medyan hızı | Serbest akış medyanı |
    |---|---|---|---|---|
    | 1 | 4.208 | %31,3 | 50 | 50 |
    | 2 | 2.434 | %18,1 | 48 | 50 |
    | **3** | **6.768** | **%50,4** | **27** | **30** |
    | 4 | 21 | %0,2 | 12 | 26 |
    | 5 | 8 | %0,1 | 8,8 | 29,1 |

  - **Sınıf 5:**
    - 14.351 segmentin 10.294'ünde görülüyor.
    - Satırlarının %43,2'si 07–10 / 17–20 TR saatlerinde (günün %25'i), %76,8'i hafta içi.
    - En sık görüldüğü segment 17774: bin'lerinin %59,7'si sınıf 5, medyan 5 km/s.
  - **Şüpheli işaretlerin açıklaması:**
    - **05:00'te sınıf 3:** bu pencerede satırların %40,8'i (en düşük 04:00'te %35,1). Segmentlerin yarısında
      sınıf 3 gecenin boş yol halidir: hız serbest akışın %74'ü (medyan), satırların %81'inde oran ≥ 0,6. Yani
      "yoğun" değil, düşük hızlı ya da sinyalli yollarda olağan akış.
    - **Backtest'teki %55 yoğun payı:** sınıf 3 + 4 + 5 = 49,6 + 4,6 + 1,1 = %55,4; 6a raporundaki "yoğun payı
      %55,4" ile birebir. Gerçekten yavaş olan pay (4 + 5) %5,8.
    - **Sınıf 5 gerçek ve ayrı bir durum:** medyan 7 km/s, oran 0,18. 4'ten (13 km/s, 0,38) belirgin ayrışıyor
      ve zirve saatlerde yoğunlaşıyor.
  - **İBB / TKM kaynakları:**
    1. **İBB'nin canlı trafik haritası (birincil):** https://uym.ibb.gov.tr/yharita6/
       - Aynı TKM ucunu okur: `tkmservices.ibb.gov.tr/web/api/TrafficData/v4/SegmentData`.
       - Sayfanın JS paketinde (`assets/js/app.fbfecb71.js`, 2026-12-21'de okundu) segment rengi
         `line_opt[...][C]` ile seçilir; `C` TKM sınıfıdır.
       - Renk dizisi: `[dış çizgi, lime, green, orange, red, maroon, …, NODATA (10), TUNNEL, CLOSED]`. `C`
         yoksa 10. eleman (veri yok) kullanılır.
       - Lejant metni (aynı paket):
         `ColorScale:{TXT:{TR:{VeryHeavy:"Çok Yoğun",Heavy:"Yoğun",Moving:"Akıcı",Light:"Açık",FreeFlow:"Serbest",NoData:"Veri Yok",Closed:"Kapalı Yol"}}}`.
       - Lejant sırası: bordo = VeryHeavy, kırmızı = Heavy, turuncu = Moving, yeşil = Light, açık yeşil =
         FreeFlow.
       - Buradan çıkan eşleme: **1 Serbest (#77b791) · 2 Açık (#4d8463) · 3 Akıcı (#f9a346) · 4 Yoğun
         (#d85050) · 5 Çok Yoğun (#842320)**.
       - Bu eşleme sıkıştırılmış koddan okundu. İBB'nin sınıf tanımını yazılı olarak veren bir doküman
         bulunamadı.
    2. **İBB makalesi (ikincil, eski 5 renkli şema):** "“İBB Yol Gösteren” İLE AKILLI HAREKETLİLİK" (Dilek,
       Kurt, Öztürk, Erşahin, Özcan),
       https://uym.ibb.gov.tr/documents/library/%C4%B0BB-Yol-Gosteren-Makale.pdf:

       > "Uygulamada sunulan trafik durumu; bordo, kırmızı, turuncu, yeşil ve siyah olmak üzere 5 farklı renk
       > ile temsil edilmektedir. Bordo ve kırmızı yoğun trafik durumunu, turuncu akıcı trafiği, yeşil açık
       > trafiği, siyah ise trafiğe kapalı olan yolları temsil etmektedir."

       - Makalenin Tablo 2'si (hizmet seviyesi, km/s): bordo 1–14, kırmızı 15–29, turuncu 30–59, yeşil 60–100,
         siyah 0. Makale de turuncuyu "akıcı" sayıyor.
       - Ancak bu mutlak hız aralıkları bugünkü sınıf alanını açıklamıyor: sınıf 3'ün %61'i, sınıf 1'in %21'i
         15–29 km/s'de (makaleye göre kırmızı).
       - Bugünkü sınıf segmente göre (hız / serbest akış) veriliyor; yukarıdaki oran tablosu bunu destekliyor.
  - **Bugünkü etiketler veriyle tutarlı mı?** Hayır, bir sınıf kaymış.
    - Bizde 1 Açık · 2 Akıcı · 3 Yoğun · 4 Çok Yoğun (5 tanımsız). İBB'de 1 Serbest · 2 Açık · 3 Akıcı · 4 Yoğun ·
      5 Çok Yoğun.
    - Sonuç: haritada segmentlerin yarısı her saatte, gece de dahil, turuncu "Yoğun" görünüyor.
    - Yoğun metrikleri (`jam_*`, backtest'in yoğun kırılımı) olağan akışı da sayıyor.
    - Ekran görüntüsü 3: gece 03:45 için ~38 km/s tahmin edilen segment "Yoğun" yazıyor.
  - **Öneri (uygulanmadı):**
    - Etiketler: 1 Serbest · 2 Açık · 3 Akıcı · 4 Yoğun · 5 Çok Yoğun (İBB haritasıyla aynı).
    - Renkler, iki seçenek:
      - (a) İBB'nin paleti: #77b791, #4d8463, #f9a346, #d85050, #842320. Kullanıcı İBB haritasında gördüğünün
        aynısını görür. Seçilirse üç harita stilinde (Akşam / Gündüz / Uydu) kontrast denenmeli.
      - (b) Bugünkü renkler aynı sınıflarda kalır, 5'e koyu bordo eklenir: 1 #22c55e, 2 #a3e635, 3 #f97316,
        4 #dc2626, 5 #7f1d1d. Değişiklik yalnız etiketlerde olur.
    - Yoğun tanımı ≥ 4 (Yoğun + Çok Yoğun): serbest = 1–2, akıcı = 3.
  - **Onaylanırsa birlikte değişecekler:**
    - `congestion.js`: canlı harita, tahmin haritası, lejant ve popup'lar buradan okur. `BAR_FULL_CLASS` 4 → 5.
    - `ComparisonPage`: yoğunluk endeksi 4 dilime çevriliyor. Yeni etiketlerde endeks → sınıf eşlemesi yeniden
      seçilmeli; bu karar gerektirir.
    - `PredictionPanel.jsx`: ayrı bir ölçek kullanıyor (0,3 / 0,6 / 0,8; Açık / Orta / Yoğun / Tıkanık), bu
      PR'da dokunulmadı. Aynı kaynağa bağlanmalı.
    - `src/segment_forecast/evaluate.py`: rapor metni, serbest / yoğun kırılımı (1–2 / 3–4 → 1–2 / 4–5, 3 ayrı
      satır olabilir) ve yoğun maskesi ≥ 3 → ≥ 4. `segment_forecast_worker.metrics_row` da aynı.
    - `segment_forecast_metrics.jam_*` kolonlarının anlamı değişir. Seçenekler:
      - (i) kolonları yeniden adlandıran bir migration (ör. `heavy_*`);
      - (ii) adları koruyup kesim tarihini `docs/ops.md`'ye yazmak.
      Eski satırlar ≥ 3 ile hesaplandı; yenileriyle karşılaştırılamaz.
    - Artefaktın backtest metrikleri (`meta.json` → `backtest`, `report.md`) ≥ 3 ile hesaplandı; 6c'nin ilk
      artefaktında yeniden hesaplanır.
    - `docs/ops.md`, `CLAUDE.md`, bu rapor ve 6a raporundaki yoğun payı notu.
  - **Karar beklenen sorular:**
    1. Etiketler.
    2. Renkler: (a) mı (b) mi?
    3. Yoğun tanımı ≥ 4 mü?
    4. `jam_*`: (i) mi (ii) mi?
    5. ComparisonPage / PredictionPanel ölçeği.

- **Sınıf 5 ve 4. eşik (madde 3):**
  - Eşikler hız / serbest akış oranı üzerindedir; booster'lardan ayrı tutulur ve eğitimden sonra oturtulur,
    özellik değildir. Bu yüzden 4. eşik **yeniden eğitim gerektirmez**.
  - **Mevcut artefakta uygulanabilirlik ölçümü** (artefakt değişmedi):
    - 4. eşik backtest'in istatistik penceresinde (2026-11-15 → 12-13) her segment için oturtuldu ve 3. eşiğin
      altında kalacak şekilde kırpıldı.
    - Test haftasında (12-14 → 12-20) ölçüldü: 139 sn, tepe RSS 1,33 GB.
    - thr4 medyanı 0,206 (p10 0,155, p90 0,269); thr3 medyanı 0,351.

    | Tahminci | n | Doğruluk, 3 → 4 eşik | Sınıf-4 F1 | Sınıf-5 F1 (precision / recall) | Makro-F1 1–4, 3 → 4 eşik | Makro-F1 1–5, 4 eşik |
    |---|---|---|---|---|---|---|
    | Gerçek hız (üst sınır) | 8,04 M | %93,25 → %94,20 | 0,807 → 0,888 | 0 → 0,893 (0,910 / 0,876) | 0,904 → 0,924 | 0,918 |
    | Persistence 15 dk | 0,98 M | %81,26 → %81,68 | 0,589 → 0,604 | 0 → 0,595 (0,600 / 0,590) | 0,752 → 0,756 | 0,724 |
    | Persistence 1 sa | 0,93 M | %72,05 → %72,15 | 0,389 → 0,381 | 0 → 0,317 (0,313 / 0,321) | 0,632 → 0,630 | 0,567 |
    | Model 15 dk* | 1,01 M | %81,78 → %82,07 | 0,560 → 0,572 | 0 → 0,443 (0,800 / 0,307) | 0,748 → 0,752 | 0,690 |
    | Model 1 sa* | 1,00 M | %78,80 → %78,99 | 0,474 → 0,481 | 0 → 0,323 (0,812 / 0,202) | 0,702 → 0,704 | 0,628 |

    \* Üretim artefaktı tüm veriyle yeniden eğitildi; test haftası eğitimde olduğu için model satırları
    iyimser.

  - **Yorum:**
    - Gerçek hızla 4. eşik 5'i iyi ayırıyor (F1 0,89) ve 4'ü de düzeltiyor: 4'ün precision'ı 0,75 → 0,93,
      çünkü eskiden 5'ler 4'e düşüyordu.
    - Model 5'i temkinli tahmin ediyor (precision 0,80; recall 0,31 / 0,20): hız tahmini ortalamaya çekildiği
      için en yavaş uçlar kaçıyor.
    - Genel doğruluk etkisi küçük: +0,2–0,3 puan.
    - Makro-F1'in 1–5 kümesinde düşük görünmesi 5. sınıfın zorluğundan; aynı 1–4 kümesinde 4 eşik eşit ya da
      daha iyi (persistence 1 sa hariç, −0,002).
  - **Öneri:** mevcut artefakta şimdi uygulanmadı. Gerekçeler:
    1. 5'in etiketi ve yoğun tanımı madde 2 kararına bağlı.
    2. Uygulamak yeni bir artefakt sürümü demek: yeni `segments.parquet`, `meta.json` ve yeniden hesaplanmış
       backtest sınıf metrikleri, ardından Pi'ye kopyalama.
    3. 6c trainer'ı zaten yeni artefakt üretecek.

    6c'de trainer `train --n-classes 5` ile çağrılır (planda 6.6 notu). Karar 6c'den önce isteniyorsa mevcut
    artefaktın eşiklerini yeniden oturtan küçük bir CLI komutu eklenebilir; booster'lar aynı kalır.
  - **Bu PR'daki hazırlık:** `--n-classes 5` sentetik veriyle uçtan uca koştu (154 segment, 40 gün; 295 sn,
    tepe RSS 931 MB).
    - Artefakt `thr1..thr4`, `meta.json` → `classes` [1, 2, 3, 4, 5], `SegmentForecaster.classes` 1–5.
    - Rapor başlığı "üretilebilen sınıflar 1–5".
    - Sentetik veride 5. sınıf yok; 4. eşik genel varsayılana (0,15) düştü, beklenen davranış.

- **Plandan sapmalar ve nedenleri:**
  - **ComparisonPage renkleri değişti:** yoğunluk renkleri artık tek kaynaktan geliyor; #84cc16 → #a3e635,
    #ef4444 → #dc2626 (canlı haritayla aynı). Eşikler ve etiketler aynı kaldı.
  - **PredictionPanel'e dokunulmadı:** ayrı bir ölçeği var (0,3 / 0,6 / 0,8; Açık / Orta / Yoğun / Tıkanık).
    Etiket kararıyla birlikte bağlanması daha doğru.
  - **Sınıf 5'in geçici görünümü:** talimattaki gibi etiket "5", renk en ağır sınıfınki (#dc2626, 4'le aynı).
    Lejantta iki kırmızı satır var; karar sonrası ayrışacak.
  - **`n_classes` varsayılanı 4:** mevcut artefakt ve bugünkü etiketlerle uyumlu kalsın diye. 5 yalnız açıkça
    istenince kullanılır.
  - **Etikette sunulan tahminci:** plan "model sürümü · son güncelleme" diyordu; talimat gereği tahminci de
    eklendi (`model` / `persistence` / `profil`).
  - **Yenileme 5 dk:** worker 15 dk'da bir üretiyor; 5 dk'lık yenileme yeni turu en geç 5 dk gecikmeyle
    gösterir. Bir istek ~200 KB, gzip'le ~63 KB (6a ölçümü).

- **Testler:**
  - `pytest tests/unit -q` → **515 passed** (`main`'de 504). Yeniler:
    - `test_monitor_checks` 6: `redis_memory` %85 sınırı, tahliyenin 5 durumu.
    - `test_monitor_worker` 1: sayaç artışı → critical → düzelme; taban anahtarı TTL'siz.
    - `test_segment_forecast_live` 4: 5 sınıflı eşikler 5 üretir; makro-F1 verilen sınıflarda; run'ın sınıf
      kümesi metriğe geçer; artefakt sınıfları meta'dan ya da eşik kolonlarından gelir. Run blob testine de
      `classes` eklendi.
  - `pytest tests/integration -m integration` (dev compose, `REDIS_PORT=6380`) → **36 passed**.
  - `ruff check --select F,E9,B` değişen 11 .py dosyasında → All checks passed.
  - Frontend: `npm run lint` → sorun yok (`--max-warnings 0`); `npm run build` → 85 modül, başarılı.
  - Tarayıcı (Chrome; dev API ve dev Redis'e yayımlanmış gerçek tahmin): konsolda tek hata var, kasıtlı
    silinen `segfc:h:720` için 404.

- **Kabul kanıtları:** ekran görüntüleri `docs/reports/img/faz6b/` altında.
  - Ortam: dev DB'deki son canlı anlık görüntü 2026-12-16 15:05 TR. Tahmin 2026-12-21 03:00 TR'de gerçek
    artefaktla (`v20261221_1122`, 14.246 segment) üretilip dev Redis'e yazıldı.
  - Canlı ve tahmin farklı günlere ait; prodda ikisi aynı ana denk gelir.

  1. `1_simdi_canli.jpeg`: Şimdi (canlı); lejantta 5 satırı.
  2. `2_tahmin_1sa.jpeg`: +1 sa, şeritte "Tahmin: 03:45 için · v20261221_1122 · son güncelleme 03:00 ·
     tahminci: model".
  3. `3_tahmin_popup.jpeg`: tahmin popup'ı (segment 10841, 03:45, "Yoğun", ~38 km/s, model).
  4. `4_tahmin_yok_canliya_dusus.jpeg`: `segfc:h:720` silindikten sonra +12 sa. Şeritte "Bu ufukta güncel
     tahmin yok · canlı gösteriliyor", harita canlı veriyi gösteriyor.
  5. `5_canli_sinif5_popup.jpeg`: canlı sınıf 5 (segment 1089, ŞİŞLİ, ~5 km/s); durum "5", çubuk dolu.
  6. `6_mobil_menu_ufuk.jpeg`: 390×844 mobil menüde ufuk ızgarası.
  7. `7_mobil_tahmin_1sa.jpeg`: mobilde +1 sa ve bilgi şeridi.

- **Canlıya alırken yapılacak tek seferlik işler:** migration ve env değişikliği yok; deploy frontend'i ve
  worker'ı yeniler.
  1. Tahliye sayacı (ilk monitor turundan sonra, en geç 5 dk):
     ```bash
     docker exec traffic_redis redis-cli INFO stats | grep evicted_keys        # beklenen 0
     docker exec traffic_redis redis-cli GET monitor:redis_evicted_keys         # INFO'daki değerle aynı
     docker exec traffic_redis redis-cli TTL monitor:redis_evicted_keys         # -1 (TTL'siz)
     docker exec traffic_redis redis-cli GET monitor:status | grep -oE '"redis_(used_pct|evicted_keys)": [0-9.]+'
     ```
     - İlk turda alarm gelmez, yalnız taban alınır.
     - `evicted_keys` şimdiden 0'dan büyükse 6a'dan beri tahliye olmuş demektir: `docs/ops.md` "Redis
       belleği".
  2. Harita: https://traffic.oguzhangokcekoca.com → alttaki ufuk seçici.
     ```bash
     curl -s https://traffic.oguzhangokcekoca.com/api/v1/segments/forecast/meta | python3 -c "import json,sys; d=json.load(sys.stdin); print(d.get('version'), d.get('classes'), d.get('served'))"
     ```
     - +1 sa'te şeritteki sürüm `/meta`'daki `version` ile aynı olmalı.
     - `classes` deploy'dan sonraki ilk tahmin turunda (≤ 15 dk) görünür: `[1, 2, 3, 4]`.
     - Segment artefaktı henüz etkin değilse (6a raporu, tek seferlik işler 2. adım) şerit "Bu ufukta güncel
       tahmin yok · canlı gösteriliyor" der; bu beklenen davranış.
  3. Sınıf etiketi kararı verilince değişiklik ayrı bir PR'da gelir.

- **Açık kalan riskler:**
  - **Etiketler yanlış anlam taşıyor:** karar verilene kadar canlı ve tahmin haritası sınıf 3'ü "Yoğun"
    gösteriyor (6b öncesiyle aynı). Yoğun metrikleri olağan akışı da sayıyor.
  - **Tahliye alarmı olaydan sonra haber verir:** silinen anahtarı geri getirmez; ilk tahliyeden en geç 5 dk
    sonra gelir. Alarmın kendi durum anahtarı (`alert:state:redis_eviction`) da TTL'li: tahliye onu silerse
    alarm yeniden gönderilir (gürültülü olur ama sessiz kalmaz).
  - **İBB eşlemesi koddan okundu:** İBB harita paketini değiştirirse kaynak satırları değişebilir. Yazılı resmi
    tanım bulunamadı.
  - **4. eşik ölçümü iyimser:** model satırları test haftasını eğitimde görmüş üretim artefaktıyla ölçüldü.
  - **Lokasyon tahmini ölçeği:** "Tahmin Oluştur"daki yoğunluk endeksi → sınıf eşlemesi sezgisel (0,25'lik
    adımlar); TKM sınıfıyla kalibre değil.
- `/pr-review` çalıştırılmadı (kişisel repo; Teamfluencer kuralı geçerli değil).

### Faz 6b2 — Sınıf etiketleri ve paleti (İBB eşlemesi), yoğun = sınıf ≥ 4, lokasyon tahminleri 5 sınıf
- **Branch / PR:** `faz-6b2-sinif-etiketleri` (`main` @ `a3ea8b0`'dan) · 
  https://github.com/oguzhangkckc/python-traffic-prediction/pull/20
- **Kapsam:**
  - Kullanıcının 2026-12-21 Faz 6b2 talimatındaki 5 madde. Etiket kararı Faz 6b raporundaki öneriyle onaylandı.
  - Migration yok, yeni env değişkeni yok.
  - Model tarafı (5. sınıf için 4. eşik, `train --n-classes 5`) 6c'de; dokunulmadı (madde 5, plan 6.6 notu).
- **Yapılanlar:**
  - **Etiketler (madde 1).** Tek kaynak `frontend/src/utils/congestion.js`: 1 Serbest · 2 Açık · 3 Akıcı ·
    4 Yoğun · 5 Çok Yoğun. Hepsi buradan okur: canlı harita, tahmin ufukları, lejant, lokasyon tahminleri (harita
    vurgusu, yüzen işaretçi, popup'lar), `PredictionPanel`, `ComparisonPage`.
    - Popup çubuğu sınıf / 5 (`BAR_FULL_CLASS` 4 → 5): 4 Yoğun %80, 5 Çok Yoğun %100.
    - Lokasyon tahmini popup'larında yoğunluk satırı "[Yoğun] %72" (sınıf çipi + yüzde). Çubuk da sınıf / 5
      (önce yoğunluk yüzdesiydi).
    - `PredictionPanel` kendi ölçeğini (0,3 / 0,6 / 0,8; Açık / Orta / Yoğun / Tıkanık) bıraktı. Renk ve etiket
      sınıftan geliyor (halka rengi, etiket çipi); halka yoğunluk endeksiyle dolmaya devam ediyor (ortadaki
      yüzdeyle aynı sayı).
  - **Renkler (madde 2).** İBB canlı haritasının 5'li paleti. Kaynak: https://uym.ibb.gov.tr/yharita6/ →
    `assets/js/app.fbfecb71.js` (2026-12-21'de okundu; Faz 6b raporundaki sınıf anlamı araştırmasıyla aynı
    paket). Kaynak congestion.js yorumunda da var.

    | Sınıf | Etiket | Renk | Koyu zemin (~#1a1a1a) kontrastı | Açık zemin (~#f2efe9) kontrastı |
    |---|---|---|---|---|
    | 1 | Serbest | `#77b791` | 7,43 | 2,04 |
    | 2 | Açık | `#4d8463` | 3,98 | 3,82 |
    | 3 | Akıcı | `#f9a346` | 8,58 | 1,77 |
    | 4 | Yoğun | `#d85050` | 4,30 | 3,53 |
    | 5 | Çok Yoğun | `#842320` | **1,86** | 8,16 |
    | — | Veri yok (önce) | `#475569` | 2,30 | 6,60 |
    | — | Veri yok (sonra) | `#8b93a1` | 6,23 | 2,95 |

    - Kontrast WCAG göreli parlaklığıyla hesaplandı. Zeminler CARTO dark_all ve voyager'ın kara rengi.
    - Çizgi grafik öğesi; WCAG 1.4.11'in 3:1 ölçütüne göre değerlendirildi. Açık zeminde 1 ve 3, koyu zeminde 5
      bu ölçütün altında.
    - Asıl zemin karodaki yolun kendisi. Ekran görüntülerinden ölçülen baskın renkler: koyu modda yol `#474853`,
      zemin `#0e0e0f`; açık modda zemin `#fcf9f5`.
      - Koyu yolda Çok Yoğun **1,03** (görünmüyor), eski "Veri yok" 1,19; Açık 2,07, Yoğun 2,23.
      - Açık zeminde Serbest 2,23, Akıcı 1,93.
    - **Karar (ekran görüntüleriyle):** paletin renkleri değişmedi; üç ek önlem alındı.
      1. **Çok Yoğun'a kontur, yalnız koyu ve uydu katmanında.** Sınıf 5 segmentlerinin altına açık `#ffe4e1`
         kontur çiziliyor (çizgiden 3 px kalın; yola karşı 7,5, bordoya karşı 7,8). Bu, İBB'nin `thin_line()`
         dizisindeki "outline" katmanının karşılığı.
         - Kontur ayrı bir Leaflet pane'inde (`segment-casing`, z-index 399), segment katmanının altında.
         - Yalnız sınıf 5 segmentleri çiziliyor (görünümde 37 path, tümü ~%1); gündüz katmanında hiç yok.
         - Lejantta Çok Yoğun noktası aynı renkte halkalı.
      2. **"Veri yok" `#8b93a1`.** Koyu yola karşı 2,93, açık zemine karşı 2,95. Eski renk koyu yolda hiç
         görünmüyordu (6b öncesi ekran görüntüsünde de).
      3. **Etiketler sınıf renginde çip.** Önce metin sınıf rengiyle yazılıyordu:
         - gece popup'ında (`#1e293b`) Çok Yoğun 1,56;
         - gündüz popup'ında Serbest 2,34, Akıcı 2,03.

         Metni tonlamak 4 ile 5'i gece neredeyse aynı renge (`#df6d6d` / `#db6f6c`), 1 ile 2'yi gündüz aynı yeşile
         indiriyordu. Bu yüzden çipin arka planı paletin tam rengi, yazısı koyu (`#0f172a`; 1, 3, 4) ya da
         beyaz (2, 5). Çip içi kontrast 4,05–9,9.
         - Popup'lar (canlı, tahmin ufku, lokasyon tahmini), yüzen işaretçi, `PredictionPanel` ve
           `ComparisonPage` tooltip'i çip kullanıyor.
         - Panelde yüzde artık nötr metin rengiyle; halka sınıf renginde.
  - **Yoğun = sınıf ≥ 4 (madde 3).** `src/segment_forecast/evaluate.py` → `JAM_MIN_CLASS = 4`.
    - Backtest: `class_metrics` (jam precision / recall), `evaluate_horizon` dilimleri (yoğun olmayan 1–3,
      yoğun 4–5).
    - `format_report` başlığı "Yoğun olmayan (gerçek sınıf 1–3) ve yoğun (gerçek sınıf 4–5) — MAE km/s",
      kolonlar "Yoğun olmayan … / Yoğun … / Yoğun payı". Sınıf notunda etiketler yazıyor.
    - Artefakt `meta.json` → `jam_min_class: 4` (`model.py`). Rapor bu alandan okur; alanı olmayan eski
      artefakt ≥ 3'le eğitildiği için başlık "1–2 / 3–5" çıkar (test var).
    - Canlı: `segment_forecast_worker.metrics_row` → `jam_n`, `jam_mae_kmh`, `jam_precision`, `jam_recall`,
      `persistence_jam_mae_kmh` ≥ 4 ile.
    - API `/segments/forecast/metrics`: docstring tanımı ve değişiklik tarihini yazar, yanıtta
      `jam_min_class: 4`.
    - `jam_*` kolon adları korundu, migration yok. Tarih notu `docs/ops.md` → "Segment tahmini" → "Canlı
      doğruluk": deploy'a kadar yazılan satırlar ≥ 3'le hesaplandı.
  - **Lokasyon tahminleri (madde 4).**
    - Lokasyon modeli yoğunluk endeksi verir: `density_index = 1 − hız / 120` (`prediction_service.MAX_SPEED`).
    - Frontend hızı lokasyonun serbest akış hızına böler, oranı aşağıdaki sınırlarla 5 sınıfa çevirir
      (`locationClass`, `ratioClass`, `RATIO_BOUNDS`).
    - Lokasyonlarda serbest akış yoktu. `/api/v1/locations` ve `/locations/{code}` artık `free_flow_kmh`
      döndürüyor: son 28 günün `tkm_segment` saatlik ölçülmüş hızının p90'ı, en az 50 saat; azsa `null`.
      Kod: `TrafficRepository.get_free_flow_speeds` + `ITrafficRepository` sözleşmesi, `routes/traffic.py`.
      p90, sınıf tablosunun segment serbest akış tanımıyla aynı.
    - Dev DB'de (2026-11-23 → 12-16, lokasyon başına ~560 saat) 12 lokasyonun hepsinde değer var: CAGLAYAN 79,5 ·
      CAGLAYAN_DONUS 89,2 · D100_15TEMMUZ_AVRUPA 84,1 · …_DONUS 84,0 · D100_KARTAL 86,8 · …_DONUS 101,0 ·
      D100_KOZYATAGI 91,8 · …_DONUS 84,0 · FSM_AVRUPA 95,0 · FSM_AVRUPA_DONUS 94,5 · KUMKAPI 53,0 ·
      KUMKAPI_DONUS 68,0 km/s.
    - Serbest akış yoksa (`null`) eski davranış: yoğunluk eşikleri 0,25 / 0,5 / 0,75 → 1–4 (`legacyDensityClass`).
    - Örnek: FSM Avrupa +1 sa tahmini `density_index` 0,7121 → ~34,5 km/s → oran 0,364 → **4 Yoğun**.
      6b2 öncesi benzer tahmin (0,7183) "%71,8 Yoğun" turuncuydu (eski sınıf 3).
- **Oran sınırları (madde 4).** Kaynak: bin deposu 2026-11-23 → 12-20 (Faz 6b sınıf tablosuyla aynı veri),
  32.454.468 adet 15 dk satır, ≥ 50 binli 14.299 segment. Oran = hız / segment p90.
  - Yöntem: her k = 1..4 için "sınıf > k" ikili ayrımında doğruluğu en yüksek tek global kesim (0,005 adım).
    `segment_forecast.model.fit_class_thresholds`'ın segment başına değil, havuzlanmış hali. Sonuç monoton.
  - Sınıf > k ⇔ oran < θk:

    | Sınır | Oran | İkili doğruluk |
    |---|---|---|
    | θ1 (1 \| 2+) | 0,96 | %81,95 |
    | θ2 (≤ 2 \| 3+) | 0,84 | %80,33 |
    | θ3 (≤ 3 \| 4+) | 0,365 | %96,74 |
    | θ4 (≤ 4 \| 5) | 0,20 | %99,30 |

  - Bu sınırlarla segment-binlerinde: 5 sınıf doğruluğu %63,2, makro-F1 0,587.

    | Sınıf | Pay | Precision | Recall | F1 | Medyan oran |
    |---|---|---|---|---|---|
    | 1 | %23,6 | 0,630 | 0,571 | 0,599 | 0,967 |
    | 2 | %21,0 | 0,373 | 0,491 | 0,424 | 0,889 |
    | 3 | %49,6 | 0,784 | 0,743 | 0,763 | 0,739 |
    | 4 | %4,6 | 0,618 | 0,402 | 0,487 | 0,382 |
    | 5 | %1,2 | 0,735 | 0,602 | 0,662 | 0,182 |

    Yoğun (≥ 4): precision 0,820, recall 0,561.
  - Yoğun sınırları (θ3, θ4) keskin. 1 / 2 ayrımı oranla zayıf: TKM 1 ile 2'yi büyük olasılıkla oranla değil,
    mutlak hız ya da yol tipiyle ayırıyor.
  - Hesap Mac'te 2,2 sn sürdü, tepe RSS 754 MB. Sınırlar ve kaynakları congestion.js'te sabit.
- **Plandan sapmalar ve nedenleri:**
  - **Sınırlar sınıf tablosunun bantlarından alınmadı.** Faz 6b tablosundaki 0,15 / 0,30 / 0,60 oran bantları
    gösterim aralığıydı, sınıf sınırı değil. Sınırlar aynı 4 haftalık veriden doğruluk-optimal kesimle
    hesaplandı. Alternatif olarak sınıf medyanlarının orta noktaları (0,928 / 0,814 / 0,56 / 0,282) bakıldı;
    seçilmedi, çünkü sınıf payları çok dengesiz ve orta nokta yoğun sınıflarını fazla geniş tutuyor.
  - **"0,25 / 0,5 / 0,75'i kaldır" ile "serbest akış yoksa mevcut davranışa düş" birlikte uygulandı.**
    - Eşikler birincil kural olmaktan çıktı.
    - Yalnız serbest akışı olmayan lokasyonun yedeği olarak modül içi `legacyDensityClass` adıyla duruyor.
    - `densityClass`, `densityColor` ve `densityLabel` export'ları kaldırıldı.
  - **Serbest akış için backend değişti** (talimatta açıkça yoktu, gerekliydi): `free_flow_kmh` alanı,
    repository metodu ve arayüz metodu eklendi. Frontend hız tablosu tutmuyor; prod verisi her yeniden
    hesaplamada güncel.
  - **Lokasyon popup'larında hız:** "Hız tahmini" artık yoğunluktan hesaplanıyor. API `predicted_speed`
    döndürmüyor, satır önce hep "—" gösteriyordu. `PredictionPanel` zaten böyle hesaplıyordu.
  - **"Veri yok" rengi** `#475569` → `#8b93a1`. Talimattaki 5'li palette yoktu. İBB'nin `#A8A8A8`'i açık
    zeminde 2,2 kalıyor; seçilen gri iki modda da ~2,9.
  - **Kontur ve çip** talimatta yoktu; "koyu ve açık modda okunur olsun" isteği için eklendi (yukarıda
    "Karar"). Paletin renkleri değişmedi.
- **Testler:**
  - `pytest tests/unit -q` → **517 passed** (`main`'de 515).
    - Yeni `test_locations_free_flow` 2: `free_flow_kmh` repository'den yuvarlanarak gelir, az veride `null`;
      pencere 28 gün, p90, ≥ 50 saat; detay uç noktası, 404.
    - `test_segment_forecast_live` güncellendi: sınıf 3 yoğun değil, 4 ve 5 yoğun (pay, precision, recall);
      rapor başlığı ve etiketler; eski meta → "1–2 / 3–5"; canlı `metrics_row` yoğun dilimi yalnız 4;
      `/metrics` → `jam_min_class`.
  - `pytest tests/integration -m integration` (dev compose, `REDIS_PORT=6380`) → **36 passed**. Konum testi
    artık gerçek `percentile_cont` sorgusundan dönen `free_flow_kmh`'ı da kontrol ediyor.
  - `ruff check --select F,E9,B` değişen 10 .py dosyasında → All checks passed.
  - Frontend: `npm run lint` → sorun yok; `npm run build` → 85 modül, başarılı.
  - `congestion.js` mantığı node ile denendi: sınır değerleri (0,96 → 1, 0,9599 → 2, …, 0,1999 → 5), `null` / NaN
    → sınıf yok, serbest akış yok / 0 → eski eşikler, çubuk 20 / 40 / 60 / 80 / 100.
- **Kabul kanıtları:** ekran görüntüleri `docs/reports/img/faz6b2/` altında.
  - Ortam: dev DB'deki son canlı anlık görüntü 2026-12-16 15:05 TR. Önce / sonra aynı görünümde.
  - Önce:
    1. `1_once_gunduz.jpeg`: Gündüz, [41.055, 28.995] z15, eski etiketler (Açık / Akıcı / Yoğun / Çok Yoğun / 5).
    2. `2_once_aksam.jpeg`: Akşam, aynı görünüm. "Veri yok" grisi koyu yolda görünmüyor.
    3. `3_once_tahmin_paneli.jpeg`: FSM Avrupa Gidiş +1 sa, panel "71.8% Yoğun" turuncu (eski sınıf 3).
  - Sonra:
    4. `4_sonra_gunduz.jpeg`: aynı görünüm, İBB paleti. Lejant Serbest / Açık / Akıcı / Yoğun / Çok Yoğun /
       Veri yok; kontur yok.
    5. `5_sonra_aksam.jpeg`: Akşam. Çok Yoğun segmentler açık konturla seçiliyor (TEM bağlantısı, Tarlabaşı);
       lejantta halka.
    6. `6_sonra_aksam_sinif5_popup.jpeg`: gece teması (`theme-day` sınıfı sayfada geçici kaldırıldı; tema güneşe
       bağlı ve çekim 15:xx'te yapıldı). Segment 1089 (ŞİŞLİ, ~5 km/s) popup'ında "Çok Yoğun" çipi, çubuk dolu.
    7. `7_sonra_tahmin_paneli.jpeg`: FSM Avrupa Gidiş +1 sa (tahmin yeniden üretildi):
       - `density_index` 0,7121 → ~34,5 km/s → oran 34,5 / 95 = 0,364 → **4 Yoğun** (0,365 sınırının hemen
         altında).
       - Panelde "71.2%" ve "Yoğun" çipi; köprü vurgusu aynı renk (`#d85050`).
  - Tarayıcı konsolunda hata ya da uyarı yok.
- **Canlıya alırken yapılacak tek seferlik işler:** migration ve env değişikliği yok; deploy api, worker ve
  frontend'i yeniler.
  1. **Deploy zamanını not edin.** `segment_forecast_metrics.jam_*` bu andan sonra ≥ 4'le yazılır; öncesi ≥ 3.
     ```bash
     date -u +%FT%TZ   # deploy biter bitmez; docs/ops.md "Canlı doğruluk" notu bu anı kasteder
     ```
  2. Lokasyon serbest akışı:
     ```bash
     curl -s https://traffic.oguzhangokcekoca.com/api/v1/locations | python3 -c "import json,sys; [print(l['code'], l['free_flow_kmh']) for l in json.load(sys.stdin)]"
     ```
     12 lokasyonda da 40–110 km/s arası bir sayı beklenir. `None` olan lokasyonun son 28 günde 50 saatten az
     ölçümü var: eski eşiklere düşer, `docs/ops.md` "Lokasyon tahminlerinin sınıfı".
  3. Yoğun tanımı (ilk `:52` değerlendirmesinden sonra):
     ```bash
     curl -s "https://traffic.oguzhangokcekoca.com/api/v1/segments/forecast/metrics?hours=24" | python3 -c "import json,sys; print(json.load(sys.stdin).get('jam_min_class'))"   # 4
     ```
  4. Harita: https://traffic.oguzhangokcekoca.com
     - Lejantta Serbest / Açık / Akıcı / Yoğun / Çok Yoğun / Veri yok.
     - Akşam modunda (gün batımından sonra) Çok Yoğun segmentler okunur olmalı.
     - "Tahmin Oluştur" → FSM Avrupa → panelde sınıf etiketi ve rengi haritadaki vurguyla aynı olmalı.
- **Açık kalan riskler:**
  - **Yoğun metrikleri geçişin iki yanında farklı tanımlı:** kolon adı aynı, eski satırlar yeniden
    hesaplanmadı. 90 günlük tutma süresi dolana kadar karışık pencere sorgularında dikkat (ops.md notu).
  - **Lokasyon hızı ortalama:** lokasyon tahmini saatlik, birkaç segmentin ortalaması. Uçlar sıkışır;
    segment-bin sınırlarıyla lokasyon tahmini 5'e daha seyrek düşer.
  - **Serbest / Açık ayrımı kaba:** oranla 1 / 2 F1'i 0,60 / 0,42. Lokasyon tahmininde bu iki etiket arasındaki
    fark güvenilir değil; yoğun ayrımı (θ3, θ4) güvenilir.
  - **Yedekte etiket kayması:** serbest akışı olmayan lokasyonda eski eşikler sınıf numarasını korur, etiketi
    değişir. Örneğin 0,5–0,75 yoğunluk eskiden "Yoğun" turuncu, şimdi "Akıcı" turuncu. Dev'de 12 lokasyonun
    hepsinde serbest akış var.
  - **Her `/locations` çağrısı** 28 günlük bir percentile sorgusu çalıştırır (12 lokasyon × ~670 satır;
    ucuz, önbellek yok).
  - **İBB paleti koddan okundu:** İBB paketi değişirse kaynak satırları değişebilir.
- `/pr-review` çalıştırılmadı (kişisel repo; Teamfluencer kuralı geçerli değil).

### Faz 6c — Aylık segment trainer'ı (compose + systemd, bellek kapısı, şampiyon/aday kararı)
- **Branch / PR:** `faz-6c-trainer` (`main` @ `cdcfdb2`'den) · 
  https://github.com/oguzhangkckc/python-traffic-prediction/pull/21
- **Kapsam:**
  - Kullanıcının 2026-12-21 Faz 6c talimatındaki 7 madde (plan 6.6 ve Pi notları).
  - Migration yok. Yeni env değişkenleri `SEGFC_TRAINER_*` (`.env.example`).
  - Production'a, `.env`'e, B2'ye ve GitHub secrets'a dokunulmadı.
  - Dev'deki bütün turlar `--no-backup` + `ARCHIVE_ENABLED=false` ile koştu; B2 yedeği testlerde sahte yükleyiciyle denendi.
- **Yapılanlar:**
  - **Trainer servisi (madde 1).** `docker-compose.prod.yml` → `trainer`:
    - `profiles: [train]`: `up` başlatmaz, deploy'daki `up -d` etkilenmez.
    - Worker'la aynı imaj; `mem_limit: 3584m` (review'da 3g'den), `oom_score_adj: 1000`, `restart: "no"`.
    - Ortam ve volume'ler: `MALLOC_ARENA_MAX=2`, `ARROW_DEFAULT_MEMORY_POOL=system`; `traffic_archive` + `rclone_config`
      volume'leri; worker'la aynı `SEGFC_*` / arşiv yolları.
    - DB'ye yalnız `segment_geometry` için bağlanır (review); `depends_on` timescaledb + redis, komut önce
      `wait_for_service postgres`, sonra redis.
    - Komut `python -m src.segment_forecast.cli trainer`. Süreç kendi `oom_score_adj`'ini de 1000 yapar
      (`/proc/self/oom_score_adj`).
    - Bellek kapısı: host `MemAvailable` (`/proc/meminfo`; konteynerde de host değerini verir) < `SEGFC_TRAINER_MIN_MEM_GIB`
      (4,0; review'da 3,5'ten) → eğitim başlamaz, durum `atlandı`, "Segment trainer atlandı" warning'i gider.
  - **Bellek (madde 2).** Ölçüm sayıları aşağıda "Kabul kanıtları"nda.
    - Eğitim penceresi deponun son tam gününde biten 120 gündür. `train()` < 20 saatli günleri kırpar ya da maskeler.
      Nisan–Temmuz günleri depoya eklenince kendiliğinden girer; pencere yine 120 gün kalır.
    - İlk ölçümde (1M örnek) tur `mem_limit 3g`'de **eğitimden önce, bağlam kurulurken OOM** oldu.
      - Sorun örnek sayısı değildi: panel S × T = 14.245 × 11.520 hücre, kalıcı diziler ve tam boy geçici kopyalar
        birlikte 3 GB'ı aşıyordu.
      - Alt adım ölçümü (6g konteyner, her adımın tepesi VmHWM sıfırlanarak):
        `fit_class_thresholds` adım tepesi 5.139 MB, `build_profile_bank` 2.988 MB; bağlamdan sonra kalıcı kullanım ~2,1 GB.
    - Düzeltmeler (hepsi aynı sayıları üretir; aşağıda "Eşitlik kontrolü"):
      - `fit_class_thresholds`: segment başına hesap satır parçalarıyla (1000) yapılıyor → adım tepesi 5.139 → 1.931 MB.
      - `compute_profile` parça boyu 3000 → 1000 → profil bankası adımı 2.988 → 2.419 MB.
      - `FeatureContext`: S × T anomali matrisi A (626 MB) tutulmuyor.
        - R − profil yalnız gereken kolonlarda / noktalarda hesaplanır (aynı float32 işlemi).
        - Komşu ortalamaları aynı kolon parçasını dört komşuluk matrisinde paylaşır.
        - Şehir ve ilçe anomalisi kolon parçalarıyla hesaplanır.
      - `build()` içindeki `cc.astype(float32)` (her çağrıda +156 MB'lık int8'in 626 MB'lık float kopyası) kaldırıldı;
        değerler toplanırken çevriliyor.
      - `segment_ratio_stats` satır parçalarıyla çalışıyor; `_build_context` kolonları indeks dizisi kopyası yerine
        dilimle alıyor.
      - `train()` döngüsü: bir ufkun test değerlendirmesi dizileri (1M satır) ve refit yapılacaksa test booster'ı,
        sonraki ufkun eğitiminden önce bırakılıyor.
      - `FeatureContext.matrix`: özellik sözlüğü + `column_stack` kopyası yerine önceden ayrılmış matris sütun sütun
        dolduruluyor. Ölçülen tepeyi değiştirmedi (tur 4 → 6), çünkü tepe başka bir adımda oluşuyor; geçici kopyayı
        kaldırdığı için yine de bırakıldı.
    - Sonuç:
      - 1M örnek/ufukla 120 günlük tam tur 3g'ye sığıyor: tepe RSS **2.817 MB**, cgroup tepesi 2.826 MB; 3.072 MB'a
        pay ~250 MB (%8).
      - Tepe backtest ufuklarının eğitiminde oluşuyor (cgroup örneklemesi, 10–30 sn'de bir).
        - Taban ~2,60 → 2,64 GB; ufuklar boyunca ~40 MB sürünüyor.
        - Üstüne ufuk başına ~0,2 GB geçici geliyor (eğitim matrisi + LightGBM Dataset).
      - Örnek sayısı yalnız geçici kısmı etkiler: 750k yaklaşık 50 MB kazandırır (hesap, ölçülmedi). Kalıcı kısmı panel
        ve profil bankası oluşturuyor.
      - Varsayılan `SEGFC_TRAINER_MAX_TRAIN_ROWS=1000000`.
      - OOM olursa önce 750k, sonra `SEGFC_TRAINER_DAYS=90` (ops.md "Bellek bütçesi").
  - **Sınıf 5 (madde 3).**
    - `TrainConfig.n_classes` ve `cli train --n-classes` varsayılanı 5; trainer her zaman 5 kullanır.
    - Tam turun artefaktında `thr1..thr4` var; `meta.json` → `classes: [1, 2, 3, 4, 5]`, `config.n_classes: 5`.
    - Makro-F1 meta'daki sınıflar üzerinden hesaplanır (mevcut `classes_of` / `macro_f1(classes=...)` yolu).
    - 3 eşikli eski düzen için `--n-classes 4`.
  - **evaluate-artifact (madde 4).** `trainer.evaluate_artifact` + `cli evaluate-artifact --version <aday> [--champion]
    [--promote] [--no-backup]`.
    - `train()`'e iki kanca eklendi:
      - `make_latest=False`: LATEST'e dokunmaz.
      - `on_test(h, seg_ids, origin_min, preds, true)`: trainer, backtest'in test örneklerinden (son 7 gün; refit öncesi
        model / persistence / profil + gerçek hız) ufuk başına 100 bin satırı `backtest_samples.parquet` olarak
        artefakta yazar (manifest'te).
    - Şampiyon yalnız kendi `data_end`'inden (train_to) sonraki origin'lerde ölçülür.
      - Aralık = [max(adayın test_start'ı, şampiyonun data_end'i), adayın data_end'i).
      - Aralık < 6 gün (`SEGFC_TRAINER_MIN_DECISION_DAYS`) → **karar yok**, LATEST'e dokunulmaz.
    - Şampiyon aynı (segment, origin) satırlarında yeniden tahmin edilir. Ortak segmentler (iki artefaktta da olanlar)
      kullanılır.
      - Panel, değerlendirme başlangıcının 7 gün 1 saat öncesinden başlar.
      - Profili, değerlendirme başlangıcına kadarki 56 günle bellekte yenilenir (sızıntı yok, diske yazılmaz).
    - İki taraf kendi `meta.serving`'indeki tahminciyle ölçülür, yani ufuk başına %2 kuralı uygulanmış haliyle.
    - Terfi kuralı: sunulan MAE'lerin ufuklar üzeri ortalaması şampiyondan ≥ %2 (`SEGFC_TRAINER_MIN_IMPROVEMENT`) iyi
      olmalı. Kayan nokta sınırı için 1e-9 tolerans var (9,8 / 10 tam %2 sayılır).
    - Terfi → `activate_version` (manifest doğrulanır, LATEST atomik değişir) + `backup_segment_artifact`. Yedek mevcut
      yoldan gider: `models/segment/<sürüm>/`, boyut + SHA-1, `b2_backup.json`.
    - Terfi yok ya da karar yok → LATEST'e dokunulmaz. Aktif şampiyon yoksa aday terfi eder.
    - Sınıf kümeleri farklı olsa da (4 sınıflı şampiyon, 5 sınıflı aday) karşılaştırma geçerli, çünkü karar MAE'den
      verilir (plan 6.6 notu).
  - **Sonuç (madde 5).**
    - Adayın `report.md`'sine "Trainer kararı" bölümü eklenir, ardından `update_manifest_entry` çalışır. Bölümde:
      - karar ve gerekçe, şampiyon / aday, değerlendirme aralığı;
      - ufuk başına n + iki tarafın sunulan MAE'si + fark;
      - tepe RSS, cgroup tepesi, süre, başlangıçtaki MemAvailable.
    - Redis `segfc:trainer:last`: JSON (run_at, status, karar, MAE'ler, ufuk kırılımı, tepe RSS, süre, aktif sürüm,
      B2 durumu, last_ok_at), TTL 120 gün (volatile-lru).
    - Kalıcı kopya `<SEGFC_ARTIFACTS_DIR>/trainer_last.json`; Redis'te anahtar yoksa okuma dosyaya düşer.
    - Tur başında `status: sürüyor` yazılır. Süreç OOM'la öldürülürse bu kayıt kalır; sonraki tur "Segment trainer'ın
      önceki turu yarıda kaldı" warning'ini gönderir ve durum monitor detayında görünür.
    - Monitor `segfc_trainer`:
      - Son başarılı tur 35 günden (`SEGFC_TRAINER_STALE_DAYS`) eskiyse warning verir.
      - Hiç tur yoksa referans aktif artefaktın `created_at`'idir; artefakt da yoksa `segfc_model` uyarır.
      - `monitor:status`'a `segfc_trainer` yazılır (son tur, durum, karar, last_ok_at).
    - Bildirim mevcut `AlertManager.notify_event` ile gider; kanal yoksa log'a yazılır.
      - Bilgi: terfi / terfi yok / karar yok.
      - Warning: atlandı / başarısız / yarıda kaldı.
  - **Zamanlama (madde 6).** Kurulum, elle çalıştırma ve geri alma: `docs/ops.md` "Aylık trainer".
    - `deploy/systemd/traffic-segfc-trainer.service`: oneshot, `TimeoutStartSec=6h`; komut `docker compose -f
      docker-compose.prod.yml --profile train run --rm -T trainer python -m src.segment_forecast.cli trainer
      --once-per-month`.
    - `deploy/systemd/traffic-segfc-trainer.timer`: `OnCalendar=Tue..Sat *-*-02..08 01:30:00 UTC`, `Persistent=false`.
- **Plandan sapmalar ve nedenleri:**
  - **Zamanlama "ayın 2'si 01:30" yerine "ayın 2–8'i arasındaki ilk Salı–Cumartesi 01:30".**
    - Neden: ayın 2'si Pazar'a düşerse tur Pazar 02:00–04:00 kümesiyle (lokasyon retrain'i, tablo yedeği, tatbikat),
      Pazartesi'ye düşerse 02:40 profil yenilemesiyle çakışırdı.
    - Nasıl: timer o hafta Salı–Cumartesi her gece tetikler; `--once-per-month`, bu ay başarılı tur varsa hiçbir şey
      yazmadan çıkar.
    - Yan kazanç: bellek yüzünden atlanan ya da yarıda kalan tur ertesi gece yeniden denenir.
    - `Persistent=false`: Pi kapalıyken kaçan tetikleme açılışta (ör. Pazar gecesi) çalışmasın diye.
  - **Bellek düzeltmeleri `features.py`, `profile.py` ve `model.py`'de** (talimatta yalnız örnek sayısı geçiyordu).
    - 120 gün hiçbir örnek sayısıyla 3g'ye sığmıyordu.
    - Düzeltmeler çıktıyı değiştirmiyor ("Eşitlik kontrolü"). Canlı tahmin de aynı `FeatureContext`'i kullanır:
      davranışı aynı, belleği daha az.
  - **`backtest_samples.parquet` artefakta eklendi** (~10 MB; manifest'te, B2'ye gider).
    - Böylece `evaluate-artifact` trainer'dan ayrı bir CLI olarak da aynı örneklerle çalışabiliyor (ör. şampiyonun
      6 günü dolunca).
    - Trainer dışında eğitilmiş artefaktta bu dosya yok; karşılaştırma "karar yok" der.
  - **Şampiyonun profili tek profil.**
    - Değerlendirme başlangıcına kadarki 56 günle bir kez yenilenir; adayın backtest'i ise 7 günde bir yenilenen blok
      profil bankasını kullanır.
    - Canlıda profil haftalık yenilendiği için iki taraf da canlıdaki duruma denk. Şampiyonun profili, 7 günlük test
      penceresinin sonuna doğru en çok bir hafta eski kalır.
  - **`sürüyor` işareti ve yarıda kalan tur warning'i** talimatta yoktu. OOM'la öldürülen tur durum yazamaz; bunlar
    olmasa ilk iz 35 gün sonraki monitor warning'i olurdu.
  - **İş parçacığı varsayılanı 3** (`SEGFC_TRAINER_THREADS`); Pi'de worker'a bir çekirdek kalsın diye. Dev ölçümleri
    4 iş parçacığıyla yapıldı; iş parçacığı sayısı belleği değil süreyi etkiler.
- **Eşitlik kontrolü (bellek refaktörü):**
  - Sentetik veride (60 segment, 30 gün, eksik değerli) refaktörden önce `_build_context` + `build()` çıktıları kaydedildi:
    - iki bağlam (backtest kolonları ve tümü) × 3 ufuk × tüm özellikler + hedef artığı;
    - şehir / ilçe anomalisi, ff, oran istatistikleri, eşikler;
    - toplam 312 dizi.
  - Refaktörden sonra 312'sinin hepsi `np.array_equal(..., equal_nan=True)` ile aynı.
  - `nanmean`'in toplama sırası kopyanın bellek düzenine bağlı çıktı: bitişik parça kopyası son bitleri değiştirdi.
    `segment_ratio_stats` bu yüzden parçayı indeks dizisiyle kopyalıyor; sonuç eskisiyle bit düzeyinde aynı.
  - Büyük ölçekte de `main`'deki eski kodla aynı: `fit_class_thresholds` (3.500 segment, 4 ve 5 sınıf) ve
    `compute_profile` (3.500 segment, 56 gün).
- **Testler:**
  - `pytest tests/unit -q` → **540 passed** (`LC_ALL=C`; review düzeltmeleriyle, ilk PR'da 533).
  - Yeni `tests/unit/test_segment_trainer.py` (23 test; 7'si review'da, aşağıda):
    - Saf yardımcılar: `/proc` okumaları, karar kuralları (6 gün, %2, kayan nokta sınırı), değerlendirme aralığı,
      ayda bir kontrolü, bayatlık referansı, monitor kontrolü, durumun Redis TTL'i ve dosyaya düşmesi.
    - Sentetik turlar:
      - tam tur: şampiyon aynı satırlarda; terfi, LATEST, sahte B2 yüklemesi, `classes` [1..5], manifest, rapor,
        Redis, bildirim;
      - terfi yok;
      - **karar yok (şampiyon 4 gün)**;
      - şampiyonsuz ilk artefakt;
      - düşük bellek: atla + warning, last_ok_at korunur;
      - ayda bir çıkışı;
      - hata: LATEST değişmez;
      - `sürüyor` işareti ve yarıda kalan tur warning'i;
      - örneksiz `evaluate-artifact`.
  - `test_segment_forecast_live`: eğitim varsayılanı 5 sınıf; 3 eşikli eski artefaktın 1–4 üretmesi ayrıca test ediliyor.
  - Bilinen, bu PR'dan bağımsız hata: `test_holiday_calendar.py::test_matches_previous_training_tatil_algorithm`.
    - Bu kabukta (`LANG=C.UTF-8`) düşüyor; `main`'de de düşüyor.
    - Neden: `holidays` paketi bu yerelde tatil adlarını İngilizce veriyor, test Türkçe adı arıyor.
    - Üretim kodu `language="tr"` ile çağırdığı için etkilenmiyor. `LC_ALL=C` ile tüm paket yeşil.
  - `pytest tests/integration -m integration` (dev compose, `REDIS_PORT=6380`) → **37 passed**.
    - Yeni `test_trainer_round_writes_ttl_state_to_real_redis`: karar yok turu gerçek Redis'e TTL'li yazar, durum
      dosyadan okunur, 36 gün sonra monitor warning verir.
  - `ruff check --select F,E9,B` değişen .py dosyalarında → All checks passed (`features.py`'deki bir `zip`'e `strict=True`).
  - Compose:
    - `docker compose -f docker-compose.prod.yml config --services` trainer'ı listelemiyor.
    - `--profile train config` → trainer'da `mem_limit: 3758096384` (3,5 GiB), `oom_score_adj: 1000`,
      `DB_HOST: 172.29.0.10`.
- **Kabul kanıtları (madde 7).**
  - **Ortam:** Mac'te OrbStack.
    - İmaj: `traffic-api:pinned-test` (2026-11-24) + `duckdb==2.0.1 holidays==0.111`. Bunlar constraints'teki sürümler;
      imajdan sonra eklenmişlerdi. Kod salt okunur bağlandı.
    - `docker run --platform linux/arm64 -m 3g --memory-swap 3g --cpus 4`, `MALLOC_ARENA_MAX=2`,
      `ARROW_DEFAULT_MEMORY_POOL=system`.
    - Repodaki `.env` boş bir dosyayla örtüldü: yerel sırlar ve bildirim kanalları konteynere girmedi.
    - `ARCHIVE_ENABLED=false`, `--no-backup`. Redis: dev `traffic_redis` (6380).
  - **Veri:**
    - Gerçek bin deposu 2026-11-14 → 12-20 (37 gün; 11-14 13 saatlik).
    - Tam tur için 120 günlük döşenmiş depo kuruldu (2026-09-06 → 2027-01-03, 604 MB):
      - gerçek 11-15 → 12-20 olduğu gibi;
      - diğer günler gerçek 35 günlük bloğun (5 hafta, haftanın günü korunarak) kaydırılmış kopyaları.
    - Şampiyon `v20261221_1122`'nin `data_end`'i 12-21; adayın test penceresi 12-28 → 01-04, yani şampiyonun eğitim
      sonrası 7 gün.
    - Bu veride MAE'ler gerçek doğruluk değil (test haftaları eğitimdeki haftaların kopyası). Tur bellek, süre ve karar
      yolunu kanıtlar.
  - Turlar (hepsi aynı konteyner ayarıyla, 1M örnek/ufuk):

    | # | Kod | Veri | Sonuç | Tepe RSS (VmHWM) | cgroup tepe | Süre |
    |---|---|---|---|---|---|---|
    | 1 | düzeltmesiz | 120 gün | OOM (exit 137), bağlam kurulurken | — | 3g sınırı | — |
    | 2 | ilk bağlam düzeltmeleri | 120 gün | OOM, bağlam kurulurken (`fit_class_thresholds`) | — | 3g sınırı | — |
    | 3 | + eşik / profil parçalı | 120 gün | OOM, h=30 eğitiminde (önceki ufkun test dizileri) | — | 3g sınırı | — |
    | 4 | + ufuk sonu bırakma | 120 gün | **terfi** (%4,8), LATEST → aday | 2.809 MB | 2.820 MB | 27,5 dk |
    | 5 | aynı + `sürüyor` | gerçek, 36 gün | **karar yok** (0 gün), LATEST değişmedi | 1.524 MB | 1.528 MB | 13,8 dk |
    | 6 | son kod (+ matris yerinde) | 120 gün | **terfi** (%4,8: 3,30 / 3,46), LATEST → aday | **2.817 MB** | 2.826 MB | 21,8 dk |

  - Tur 4'ün "Trainer kararı" bölümü (döşenmiş veri):

    | Ufuk | n | Aday (sunulan) | Şampiyon (sunulan) | Fark |
    |---|---:|---:|---:|---:|
    | 15 dk | 100.000 | 2,71 (model) | 2,74 (model) | %+1,1 |
    | 30 dk | 100.000 | 3,19 (model) | 3,28 (model) | %+2,8 |
    | 60 dk | 100.000 | 3,32 (model) | 3,45 (model) | %+3,7 |
    | 120 dk | 100.000 | 3,39 (model) | 3,54 (model) | %+4,2 |
    | 180 dk | 100.000 | 3,37 (model) | 3,55 (model) | %+5,0 |
    | 360 dk | 100.000 | 3,43 (model) | 3,65 (model) | %+6,1 |
    | 720 dk | 100.000 | 3,51 (model) | 3,80 (profile) | %+7,7 |
    | 1440 dk | 100.000 | 3,45 (model) | 3,70 (model) | %+6,6 |
    | **Ortalama** | | **3,30** | **3,46** | |

    - Aynı satırlarda ölçüldüklerinin sağlaması: persistence ve profil MAE'leri iki tarafta ±0,005 içinde
      (15 dk persistence 2,949 / 2,948, profil 3,761 / 3,763); fark yalnız modelde.
    - Şampiyon 720 dk'da kendi `serving`'indeki profille ölçüldü.
  - Tur 5 (gerçek depo):
    - 120 günlük pencere depoda 36 tam güne düştü; 11-14 ve öncesi dışarıda kaldı.
    - Şampiyonun eğitim sonrası aralığı 12-21 → 12-21 = 0 gün → karar yok.
    - Aday `v20261221_1559` (5 sınıf, 14.246 segment) klasörde kaldı.
  - `segfc:trainer:last` TTL'i ~10,37 M sn (~120 gün); `trainer_last.json` yazıldı.
- **Canlıya alırken yapılacak tek seferlik işler:**
  1. PR merge → deploy.
     - Compose dosyası trainer'la birlikte Pi'ye kopyalanır; `up -d` trainer'ı başlatmaz.
     - Deploy api ve worker'ı yeniler. Worker yeni `FeatureContext`'le tahmin üretir; çıktı aynı.
  2. systemd (Pi host'u, bir kez). Deploy dizini `/home/www/traffic-prediction` değilse önce service'teki
     `WorkingDirectory`'yi düzeltin:
     ```bash
     # Mac'te, repo kökünde
     scp deploy/systemd/traffic-segfc-trainer.service deploy/systemd/traffic-segfc-trainer.timer <pi>:/tmp/
     # Pi'de
     sudo install -m 644 /tmp/traffic-segfc-trainer.service /tmp/traffic-segfc-trainer.timer /etc/systemd/system/
     sudo systemctl daemon-reload
     sudo systemctl enable --now traffic-segfc-trainer.timer
     systemctl list-timers traffic-segfc-trainer.timer
     systemd-analyze calendar 'Tue..Sat *-*-02..08 01:30:00 UTC'
     ```
  3. İlk elle çalıştırma (Pi'de). Diğer job'ların yoğun olmadığı bir saatte yapın: Pazar 02:00–04:00 ve Pazartesi 02:40
     dışında.
     ```bash
     cd /home/www/traffic-prediction
     export GITHUB_REPOSITORY=oguzhangkckc/python-traffic-prediction
     free -h                                   # available ≥ 4,0 GiB olmalı
     docker compose -f docker-compose.prod.yml --profile train run --rm trainer
     docker exec traffic_redis redis-cli GET segfc:trainer:last | python3 -m json.tool
     ```
     - Geometri tur başında Pi DB'sinden `/var/lib/traffic-archive/segment_forecast/segment_geometry.json`'a
       yazılır; elle kopyalama gerekmez. Çıktıda `geometry.source` = `db` ve `segments_with_geometry` /
       `segments` görünmeli (dev DB'de 13.534 geometri satırı vardı). `source` = `dosya` ise DB'ye ulaşılamamıştır
       (warning gider); `status` = `atlandı` ve `reason` "geometri yok" ise ne DB ne dosya vardır, eğitim yapılmamıştır.
     - Pi'deki bin deposu 2026-11-14'ten başlıyor; ilk tur ~40 günle eğitir.
     - Şampiyonun (LATEST) `data_end`'inden sonra 6 günden az veri varsa sonuç **karar yok** olur ve LATEST değişmez;
       beklenen budur. Şampiyon `v20261221_1122` ise 2026-12-27'den sonraki turlarda karar çıkar.
     - Tepe RSS ve süre (`peak_rss_mb`, `cgroup_peak_mb`, `duration_s`) Pi'de ölçülmedi. Bu rapora / ops.md'ye
       eklemek için not edin.
  4. Monitor kontrolü: `docker exec traffic_redis redis-cli GET monitor:status` çıktısındaki `segfc_trainer` alanı
     (`python3 -m json.tool` ile).
  5. İsteğe bağlı: Nisan–Temmuz günleri bin deposuna eklenince (ops.md "Bin deposunu Pi dışında üretip kopyalama")
     trainer onları kendiliğinden kullanır; pencere 120 günle sınırlı.
- **Açık kalan riskler:**
  - **Bellek payı:** son kodla tepe 2.826 MB (cgroup, grafla ölçüldü); sınır review'da 3,5 GiB'a çıktı, pay ~760 MB.
    - Segment sayısı ya da eski günlerdeki kapsama artarsa tepe büyür.
    - OOM'un izi `sürüyor` kaydı ve ertesi geceki warning'dir; ayar için ops.md "Bellek bütçesi".
  - **Pi'de süre ölçülmedi.** Mac'te 4 iş parçacığıyla 22–28 dk sürdü. Pi 5'te 3 iş parçacığıyla daha uzun sürer ve
    worker'ın 15 dakikalık tahmin turlarıyla CPU paylaşır. `TimeoutStartSec=6h`.
  - **Diğer konteynerlerle toplam bellek.** Sınırların toplamı (9,9 GiB) 7,8 GiB'lık RAM'i aşıyor.
    - Kapı yalnız başlangıçta 4,0 GiB'a bakar.
    - Tur sırasında worker'ın bir işi (ör. backfill DuckDB'si) büyürse çekirdek önce trainer'ı öldürür
      (`oom_score_adj` 1000).
  - **Deploy tur sırasında olursa** `docker compose down` trainer'ı durdurur (ops.md notu); tur ertesi gece yeniden denenir.
  - **İlk gerçek karar Pi'de çıkacak.** Dev'deki terfi kararı döşenmiş veride alındı. Gerçek veride aday şampiyonu
    geçmeyebilir; o zaman LATEST değişmez.
  - **Unit dosyasında sabitler:** `WorkingDirectory` ve `GITHUB_REPOSITORY` deploy.yml'deki varsayılanlardan alındı.
    `RPI_DEPLOY_DIR` değişkeni farklıysa elle düzeltilmeli.
- **Review düzeltmeleri (PR #21, 2026-12-21):**
  - **Engelleyici: Pi'de geometri yoktu, trainer sessizce grafsız eğitecekti.** `SEGFC_GEOMETRY_PATH` Pi'de yok
    (ilk eğitimin dosyası Mac'te dev DB'den üretilmişti); eski kod dosya yoksa `geometry=None` ile eğitiyordu.
    Komşuluk ve uzunluk özellikleri olmadan aday şampiyona karşı yapısal dezavantajlı başlardı, aylık döngü
    fiilen çalışmazdı. Ayrıca Pi'deki bellek ölçümü düşük çıkardı. Düzeltme:
    - `trainer.export_geometry`: `segment_geometry` (haftalık senkron) → `SEGFC_GEOMETRY_PATH`, geçici dosya +
      `replace` ile atomik. Boş tablo hata sayılır, var olan dosyanın üstüne boş liste yazılmaz. `cli
      export-geometry` de bu fonksiyonu kullanıyor (davranış farkı: boş tabloda artık hata veriyor).
    - `prepare_geometry`: DB → olmazsa var olan dosya + "Segment geometrisi DB'den alınamadı" warning'i → o da
      yoksa tur atlanır (`atlandı`, reason "geometri yok: …", "Segment trainer atlandı — geometri yok"
      warning'i). Grafsız eğitim yalnız `--allow-no-geometry` ile.
    - Kaynak ve kapsama: `segfc:trainer:last` → `geometry` (`source`, `file_segments`, `segments`,
      `segments_with_geometry`, `error`), `report.md` → "Geometri: DB'den (segment_geometry); X/Y segmentin
      geometrisi var". Kapsama için `meta.json`'a `geometry_segments` eklendi.
    - Compose: trainer'a `DB_HOST` / `DB_PORT` (diğer servislerle aynı; kullanıcı adı ve parola `.env`'den),
      `wait_for_service postgres`, `depends_on: timescaledb`.
    - Dev ölçümleri (tepe 2.817 MB) zaten grafla yapılmıştı: geometri dosyası 5,3 MB, graf 13.008 aşağı akış kenarı.
  - **Bellek payı:** trainer `mem_limit` 3g → 3584m, `SEGFC_TRAINER_MIN_MEM_GIB` 3,5 → 4,0 (ops.md bellek
    bütçesi: toplam 9,9 GiB).
  - **Sürüm temizliği:** `prune_versions` her tur sonunda (eğitim başarısız olsa da) en yeni
    `SEGFC_TRAINER_KEEP_VERSIONS` (3) sürüm + aktif (`LATEST`) + değerlendirmede kullanılan şampiyon dışındaki
    sürüm klasörlerini siler. `meta.json`'u olmayan klasörlere ve B2 yedeklerine dokunulmaz. Silinenler state'te
    `pruned`.
  - **Plan 7.9:** `test_holiday_calendar` yerel dil ayarına bağlılığı Faz 7'ye not edildi.
  - Yeni testler (birim): DB export dosyayı günceller (eski dosyanın yerine, `.tmp` kalmaz); export başarısız +
    dosya var → devam + warning; ikisi de yok → eğitim yok (`train` çağrılmaz, LATEST aynı); `--allow-no-geometry`
    → `geometry=None`; boş DB sonucu dosyayı ezmez; temizlik aktif ve şampiyonu (en eski olsalar da) silmez,
    meta'sız klasöre dokunmaz; tur sonunda eski sürümler silinir, aktif kalır. Tam tur testi kapsamayı ve rapor
    satırını doğrular.
  - Entegrasyon: trainer turu gerçek dev DB'den geometriyi yazar (`source` = `db`, dosyadaki satır sayısı =
    `segment_geometry` satır sayısı, 13.534).
  - Sonuç: `pytest tests/unit` 540 passed, `pytest tests/integration -m integration` 37 passed, ruff temiz.
- `/pr-review` çalıştırılmadı (kişisel repo; Teamfluencer kuralı geçerli değil).

---

### Faz 7a — Güvenlik ve izleme (kod tarafı)

- **Branch / PR:** `faz-7a-guvenlik-izleme` (main `f331cbd`'den) / https://github.com/oguzhangkckc/python-traffic-prediction/pull/22. Faz 7 üç PR'a bölündü:
  - 7a: Pi bilgisi ya da GitHub ayarı gerektirmeyen kod;
  - 7b: deploy güvenliği (7.1, 7.2, 7.5 deploy, 7.6 SHA + smoke + geri dönüş);
  - 7c: 7.7 runbook + 7.5 yayın yolu.

- **Yapılanlar:**
  - **7.4 admin kimlik bilgisi kapısı.** Yeni `src/services/admin_credentials.py`. `ADMIN_CREDENTIALS_ENFORCE=true`
    iken (varsayılan `false`; prod compose api ve worker'a `"true"` verir, `APP_ENV`'den bağımsız; aşağıda review
    notu) `ADMIN_PASSWORD`/`ADMIN_JWT_SECRET` için:
    - Ret koşulları: boş, bilinen varsayılan (settings varsayılanları + `.env.example`'daki `change-me`), parola
      < 12 karakter ya da JWT secret < 32 bayt.
    - API: `/admin/login` ve token isteyen tüm admin uçları **503** döner (`src/api/v1/routes/admin.py`
      `_ensure_admin_enabled`). Mesaj değişkeni ve nedeni yazar, değeri yazmaz. Panelin giriş ekranı bu
      `detail`'i gösteriyor (`frontend/src/api.js` `adminFetch`). Diğer uçlara dokunulmadı.
    - Rapor: api açılışta ve saatte bir sonucu `security:admin_credentials`'a yazar (3 sa TTL, yalnız sorun
      metinleri; `src/api/main.py`). Sorun varsa `critical` log basar.
    - Alarm: monitor `admin_credentials` critical, sorun sürdükçe açık. Kaynak api raporu; rapor yoksa worker'ın
      kendi ortamı.
    - Belge: `docs/ops.md` "Admin kimlik bilgileri". Değer `openssl rand` ile kabuk değişkenine üretilip
      `sed -i` ile `.env`'e yazılır, ardından `api --force-recreate`. Komutlar değeri içermez.
  - **7.6 (kod kısmı) migrate DB-ileride toleransı.** `src/scripts/migrate.py`:
    - Tanıma: önce `MigrationContext.get_current_heads()` ile DB'nin revision'ı imajdaki migration kümesiyle
      karşılaştırılır (tam kimlik; `get_revision`'ın kısmi eşleşmesi kullanılmıyor). Ön kontrolden sonra
      upgrade'de gelen `CommandError("Can't locate revision …")` da aynı yola gider.
    - Davranış: uyarı + exit 0. Upgrade, `stamp base` ve self-heal yok; diğer `CommandError`'lar yine düşer.
  - **7.8 indirme remote'u uyarısı:**
    - `rclone.remote_type()`: `rclone listremotes --long` çıktısında yalnız ad ve tip vardır, sır yoktur.
      Bağlantı dizesi (`:s3,…:`) ise tipi dizenin içinden okur.
    - Tip, B2 erişim kontrolünün probe'una yazılır (6 sa'te bir, `download_remote_type`).
    - `check_download_remote`: `ARCHIVE_DOWNLOAD_REMOTE` boşsa ya da tip `b2` ise `archive_download_remote`
      warning verir.
  - **7.9 holiday testi:** `holidays.Turkey(..., language="tr")`. Test `LANG=C.UTF-8`, `en_US.UTF-8`,
    `tr_TR.UTF-8` ve `C` altında, ayrıca imajın kendi `LANG=C.UTF-8`'inde geçiyor.
  - **5a worker belleği** (`monitor_worker.cgroup_memory`, `check_worker_memory`):
    - Ölçüm: cgroup v2 `memory.current` − `memory.stat:inactive_file`, `memory.max`'a bölünür (v1 yedeği var).
      %70 warning, %85 critical.
    - Günlük tepe: yerel gün başına `monitor:worker_mem_peak:<gün>`, 8 gün TTL. `monitor:status` →
      `worker_memory` (used / limit / pct / son 7 günün `peaks_mb`'ı).
  - **5b disk dolma tahmini** (`record_disk_sample`, `check_disk_forecast`):
    - Örnek: günlük `monitor:disk_daily:<gün>` (`disk_used_pct` + `db_size_bytes`), 15 gün TTL; gün içinde son
      ölçüm kalır.
    - Karar: en az 4 günlük örneğin en küçük kareler eğilimi 14 gün içinde %90'a ulaşıyorsa "Disk dolma tahmini"
      warning. Mesaj günlük artışı, tahmini tarihi ve DB'nin günlük büyümesini yazar.
    - Durum: `monitor:status` → `disk_daily`.
  - **5c predictions retention:**
    - Migration `0023_predictions_retention.py`: `add_retention_policy('predictions', 180 days,
      if_not_exists)`. Yalnız predictions hypertable ise eklenir; idempotent.
    - Okuyucu pencereleri doğrulandı:
      - `compute_forecast_metrics`: `METRIC_DAYS=7` + `created_lo = pencere − 25 sa` (`forecast_metrics.py`);
      - takas kontrolü: `SWAP_WINDOW = 7 gün` (`location_guard.py`);
      - `/comparison`: 24 sa (`predictions.py`);
      - en uzunu 8 gün.
    - Saklama süreleri `docs/ops.md` "Saklama süreleri" tablosunda.
  - **5d parça gün logu:** `model.summarize_partial_days` tek INFO satırı yazar ("86 gün dışarıda: A → B; verisiz
    81 gün, 3–13 saatli 5 gün"); gün gün liste DEBUG'da.
  - **6 Dockerfile:** `python:3.11-slim-trixie`. Debian'ı yükseltme notu `docs/ops.md` "Taban imaj".
  - **Belgeler:** `docs/ops.md`'ye eklenenler:
    - alarm tablosunda 4 yeni anahtar;
    - "Admin kimlik bilgileri", "Saklama süreleri", "Geri dönüş ve şema", "Taban imaj";
    - bellek bütçesinde worker izleme notu.

    `.env.example`'a `APP_ENV`, `ADMIN_CREDENTIALS_ENFORCE`, `ADMIN_USERNAME`, `ADMIN_PASSWORD`, `ADMIN_JWT_SECRET`
    eklendi (örnek değer `change-me`). `CLAUDE.md` güncellendi.

- **Plandan sapmalar ve nedenleri:**
  - **Worker belleği `memory.current`'ın kendisi değil, `inactive_file` düşülmüş hali** (`docker stats` ile aynı
    tanım). `memory.current` page cache'i de sayar. Parquet okuyup yazan worker'da bu, çekirdeğin geri
    alabileceği bellekle sınırı yalancı doldurur ve %85 critical'ı boşuna tetiklerdi.
  - **Günlük "tepe" 5 dk'lık örneklerin en büyüğü.** `memory.peak` konteyner açılışından beri tek değer verir,
    güne bölünemez. 5 dk'dan kısa sıçramalar kaçabilir; retrain alt süreci zaten kendi `peak_rss_mb`'ını
    raporluyor.
  - **Admin kapısı token doğrulamasını da kapatıyor** (yalnız login değil). Varsayılan JWT secret herkesçe
    bilinir: onunla imzalanan token login'siz admin yetkisi verirdi.
  - **Alarmın kaynağı api'nin Redis raporu.** Monitor worker'da çalışıyor, ama talimattaki düzeltme adımı yalnız
    api'yi yeniden oluşturuyor. Worker kendi (eski) ortamına baksaydı alarm düzelmezdi. Rapor yoksa worker ortamı
    yedek.
  - **`.env.example`'da `ADMIN_*` yoktu.** Örnek satırlar eklendi; örnek değer `change-me` da varsayılan sayılıyor.
    Test, örnek dosyadaki değerlerin bilinen varsayılanlar kümesinde olduğunu denetliyor.
  - **İndirme remote'unun tipi 5 dk'da bir değil, B2 erişim kontrolüyle 6 sa'te bir okunuyor.** Her monitor
    turunda rclone alt süreci açılmasın diye. Deploy sonrası ilk monitor turunda probe zaten çalışır, çünkü eski
    probe'larda tip yok. Native b2'yi saran `alias`/`crypt` remote'ları çözülmüyor (bugünkü kurulumda yok).
  - **Disk tahmini için en az 4 günlük örnek gerekiyor.** Deploy'dan sonraki ilk 3 gün tahmin yok. Tek günlük
    sıçrama alarm üretmesin.

- **Yeni env değişkenleri:** `ADMIN_CREDENTIALS_ENFORCE` (bool, varsayılan `false`; `docker-compose.prod.yml` api ve
  worker'a `"true"`). Var olan `APP_ENV` / `ADMIN_*` `.env.example`'a belgelendi.

- **Migration'lar:** `0023` (predictions 180 gün retention; idempotent, hypertable guard'lı, yalnız ekleme).

- **Test çıktısı:**
  - `LC_ALL=C pytest tests/unit -q` → **580 passed**, 1 warning (fastapi/httpx deprecation, ilgisiz).
  - `env -u LC_ALL LANG=C.UTF-8 pytest tests/unit -q` → **580 passed**.
  - `REDIS_PORT=6380 REDIS_PASSWORD= LC_ALL=C pytest tests/integration -m integration -q` → **40 passed**. Yeni
    `test_migrations_integration.py`: 0023 sonrası tek retention işi 180 gün, SQL iki kez koşunca tek iş,
    `_db_heads` = kodun head'i.
  - `ruff check --select F,E9,B` (değişen + yeni .py) → All checks passed.
  - Trixie imajının içinde (`docker build`, arm64): `python -m pytest tests/unit` → 579 passed + 1. Düşen test
    `test_matches_legacy_2025_csv_for_every_day`: fixture CSV'si `.dockerignore` ile imaja girmiyor, ben de mount
    etmemiştim. Mount edilince `test_holiday_calendar.py` 28 passed.

- **Kabul kriterleri kanıtı:**
  - **7.4:** `tests/unit/test_admin_credentials.py` (24 test):
    - enforce + varsayılan parola → login 503 (APP_ENV development da production da), "Admin girişi kapalı: ADMIN_PASSWORD varsayılan değerde",
      `admin123` mesajda yok;
    - varsayılan secret'la imzalanmış token → 503;
    - güçlü değerler → 200, yanlış parola → 401;
    - enforce=false iken varsayılanlar çalışır (APP_ENV production olsa da); `APP_ENV` sonucu değiştirmez;
    - `ADMIN_CREDENTIALS_ENFORCE` env'den okunur, varsayılanı `false`;
    - sınırlar dahil (12 karakter / 32 bayt; `ş` × 16 = 32 bayt).

    Monitor: `test_admin_credentials_follow_api_report_over_worker_env` (rapor yokken worker ortamı → critical;
    api `[]` yazınca düzelir; değer mesajda yok). İmajda uçtan uca deneme:
    - varsayılanlarla `['ADMIN_PASSWORD varsayılan değerde', 'ADMIN_JWT_SECRET varsayılan değerde']`;
    - ops.md'deki `openssl` + `sed -i` adımları sahte bir `.env`'de → `tamam`, dosya izni 640 korundu, hiçbir değer
      ekrana basılmadı.
  - **7.6 (kod):** `tests/unit/test_migrate.py` +4 test:
    - DB `0999` → exit 0, `fake.calls == []`;
    - upgrade'de "Can't locate revision" → exit 0;
    - başka `CommandError` → düşer;
    - `"002"` kısmi kimliği bilinmeyen sayılır.

    Gerçek dev DB'de `UPDATE alembic_version SET version_num='0099'` →
    `python -m src.scripts.migrate` → **exit 0**, log: `WARNING DB şeması bu imajın kodundan ileride: DB'deki
    revision ['0099'] bu imajda yok (kodun son migration'ı 0023) … şema geri ALINMIYOR`. `alembic_version` 0099
    olarak kaldı. 0023'e geri alınınca migrate "Şema güncel." dedi.
  - **7.8:** `test_download_remote_check` (5 durum), `test_remote_type_*` (sahte çıktı, bağlantı dizesi, hata, rclone
    yok, gerçek rclone 1.73 ile sahte config: `b2 → b2`, `b2s3 → s3`), `test_native_b2_download_remote_warns`.
  - **7.9:** dört yerel ayarda 28 passed (yukarıda). Düzeltme öncesi `LANG=C.UTF-8` → 1 failed.
  - **5a:** `test_worker_memory_*`, `test_cgroup_memory_reads_v2_and_v1`. Gerçek konteynerde (`-m 2560m`, trixie
    imajı): `cgroup v2: True`, `limit 2560 MB, kullanım 43 MB -> 343 MB` (300 MB ayırma görüldü).
  - **5b:** `test_disk_forecast_*`: günde %3 artış ve son gün %58 → "~2026-12-15", "günde +1024 MB". Günde %2 ya
    da 3 örnek ya da zaten %90 → susar. `test_disk_forecast_from_daily_samples` (Redis TTL 15 gün).
  - **5c:** dev DB'de migrate → `Running upgrade 0022 -> 0023`. `timescaledb_information.jobs`:
    `policy_retention | {"drop_after": "180 days"} | 1 day`. Bloğu ikinci kez koşmak: `NOTICE: retention policy
    already exists … skipping`, iş sayısı 1.
  - **5d:** `test_partial_day_summary_is_one_line`.
  - **6:** `docker build` → `PRETTY_NAME="Debian GNU/Linux 13 (trixie)"`, `pg_dump (PostgreSQL) 17.12`,
    `rclone v1.76.1`, `Python 3.11.18`, `lightgbm 4.7.0`, `duckdb 2.0.1`, `import src.api.main` tamam.

- **Canlıya alırken yapılacak tek seferlik işler:**
  1. **Deploy'dan önce admin girişinin kapanıp kapanmayacağını gör.** Bugünkü imajla çalışır, değer yazdırmaz;
     komut PR açıklamasında. Prod compose kontrolü her durumda açar: sonuç `tamam` değilse deploy'la admin paneli
     kapanır. Değerleri `docs/ops.md` "Admin kimlik bilgileri"ne göre deploy'dan önce ya da sonra değiştir.
  2. **`APP_ENV`'e dokunmak gerekmiyor:** admin kontrolünü etkilemez, yalnız log biçimini belirler.
  3. **Deploy'dan sonra:** migrate logunda 0023, retention işi, `monitor:status`'ta `admin_credentials` /
     `worker_memory` / `b2_access.download_remote_type`, imajın Debian ve `pg_dump` sürümü (komutlar PR
     açıklamasında).
  4. **predictions retention'ın ilk turu** (günde bir) `created_at`'i 180 günden eski chunk'ları kalıcı siler.
     Doğruluk geçmişi `location_forecast_metrics`'te kalır. Silinecek miktarı görmek ve istenirse önce dışarı
     almak için komut PR açıklamasında.

- **Açık kalan riskler:**
  - **Admin değerleri varsayılandaysa** deploy anında admin paneli kapanır (istenen davranış). Panel 503'ün
    `detail`'ini gösteriyor; site etkilenmez.
  - **`worker_memory`'nin ilk günleri:** eşik %70 = 1792 MB. Bütçe tablosundaki segment tahmini tur tepesi
    (~1,15 GB) bunun altında. Ama
    Pazar 02:00 retrain alt süreci aynı cgroup'ta ve 5 dk'lık örneğe denk gelirse warning görülebilir. Gerçekse
    bütçe tablosuna, yanlış alarmsa eşiğe bakılır.
  - **Disk tahmini doğrusal.** drop_chunks olayında disk alarm vermeden %58'e çıkmıştı. %58'deki bir diskte 14
    gün kuralı ancak eğilim günde ≥ %2,3 ise uyarır; daha yavaş büyüme 14 günden sonra %90'ı bulur ve önce
    `disk` warning (%80) gelir. Chunk birikimini ayrıca `archive_chunks` ve `archive_drop_chunks` yakalıyor.
  - **7.6'nın geri dönüş tarafı** (önceki SHA'ya dönüş, smoke test) 7b'de; migrate toleransı orada gerçek bir
    geri dönüşle denenecek.
- **Review düzeltmesi (PR #22, 2026-12-22):** admin kontrolü `APP_ENV`'den ayrıldı. Pi'deki `APP_ENV` bilinmiyor
  (`.env.example`'dan kopyalandıysa `development` ve kontrol prod'da hiç çalışmazdı). `APP_ENV=production` ise
  logları JSON'a çevirir, oysa ops akışı logları grep ile ve çok satırlı traceback'leriyle okuyor.
  - Yeni ayar `ADMIN_CREDENTIALS_ENFORCE` (varsayılan `false`); `docker-compose.prod.yml` api ve worker
    environment'ında `"true"`, `env_file`'ı ezer. `credential_problems` buna bakar; Redis raporunda `app_env`
    yerine `enforce`.
  - Testler: enforce=false → sorun yok (APP_ENV ne olursa olsun); enforce=true + varsayılan/zayıf → 503 ve monitor
    critical (APP_ENV development iken); APP_ENV değeri sonucu değiştirmez (parametrik); env okuma.
- `/pr-review` çalıştırılmadı (kişisel repo; Teamfluencer kuralı geçerli değil).

### Faz 7b — Deploy güvenliği (kod tarafı)

- **Branch / PR:** `faz-7b-deploy` (main `41c7ce4`'ten) / https://github.com/oguzhangkckc/python-traffic-prediction/pull/24. GitHub ayarları ve Pi adımları (paket
  görünürlüğü, secret silme, geri dönüş tatbikatı) kullanıcıda, sırasıyla PR açıklamasında.

- **Yapılanlar:**
  - **7.1 GHCR: karar public.**
    - Gerekçe: imajlarda sır yok, repo zaten public. Pi'deki PAT ile login ve süresinin takibi gereksizleşiyor.
    - Workflow'dan `GHCR_PAT` / `GHCR_USERNAME` ile `docker login` kaldırıldı. Paketler public yapılmadan merge
      edilirse deploy imaj çekme adımında durur, hiçbir şey değişmez.
    - `.env.example` ve ops.md'deki `SECRET_EXPIRY_GHCR_PAT` örneği kaldırıldı.
    - `.dockerignore` alt dizinlerdeki `.env*` dosyalarını da dışlıyor (`frontend/.env.local` yerel derlemede
      imaja girmesin; CI temiz checkout'tan derlediği için bugün etkilenmiyordu).
  - **7.2 sürüm sabitleme.**
    - `timescale/timescaledb:2.29.1-pg16@sha256:252a443e…` ve `redis:7.4.10-alpine@sha256:e7723ff7…`.
    - Yükseltme prosedürü: ops.md "Sürüm sabitleme ve yükseltme" (önce volume yedeği, tag + digest, `ALTER EXTENSION`,
      geri dönüş sınırı).
  - **Loopback portlar (7.15).** api `127.0.0.1:8001:8000`, frontend `127.0.0.1:8002:80`. ufw notu ops.md "Portlar ve
    ufw"de.
  - **7.6 deploy güvenliği.** Akış `deploy/deploy.sh`'a taşındı; workflow onu scp ile kopyalayıp ssh ile çağırır,
    GitHub yokken Pi'de elle de çalışır.
    - Compose imajları `${IMAGE_TAG:-latest}`; deploy `IMAGE_TAG=sha-<7>` ile çeker. `.deploy_state`
      (`current` / `previous` / `at`) deploy dizininde.
    - `docker compose down` ve `--force-recreate` kaldırıldı: `up -d --remove-orphans`. Normal deploy'da DB ve Redis
      yeniden başlamaz.
    - Trainer çalışıyorsa en çok 90 dk beklenir, sonra açık mesajla durulur.
    - Smoke test `deploy/smoke_test.py` (stdlib, Pi'nin python3'ü; yoksa api imajıyla): 5 dk içinde health 200 +
      `data_age_seconds` < 600, deploy öncesinde `segfc:meta` varsa meta 200. Ardından worker `running` olmalı.
    - Başarısızsa `IMAGE_TAG=<önceki> up -d` ve yeniden smoke test; job kırmızı biter. Ne olduğu `SUMMARY|`
      satırlarından job özetine yazılır.
    - Redis `deploy:last` `{tag, sha, status, rollback, reason, at, trigger}` 90 gün TTL'li. Monitor
      `deploy_rollback`: `rolled_back` → warning; `rollback_failed` / `failed` → critical. Sonraki başarılı deploy
      kapatır.
    - `workflow_dispatch` girdisi `tag`: derleme atlanır, o etikete deploy edilir (geri ya da ileri).
    - Deploy job'u `concurrency: deploy-pi` (iki deploy üst üste binmez) ve `timeout-minutes: 130`.

- **Plandan sapmalar ve nedenleri:**
  1. **Smoke test'in veri yaşı koşulu deploy öncesine bağlı.** Deploy'dan önce health ya da veri tazeliği zaten
     bozuksa (TKM kesintisi) o turda veri yaşı aranmaz, yalnız health 200 (+ meta). Yoksa TKM kesintisinde her deploy
     (toplamayı düzelten bir deploy da) geri dönerdi, dönüşün smoke testi de aynı nedenle düşüp `rollback_failed`
     verirdi. Özete "zaten bozuktu" satırı düşer.
  2. **Trainer tespiti ada göre değil compose etiketiyle.** `com.docker.compose.project=traffic-prediction` +
     `service=trainer`. `--filter name=trainer` Pi'deki başka projelerin adında "trainer" geçen konteynerlerini de
     yakalardı. Gerçek `compose run` konteyneriyle denendi.
  3. **Deploy adımında `appleboy/ssh-action` yerine düz `ssh`.** Betiğin çıktısı ve çıkış kodu runner'da kalır, job
     özeti ondan yazılır. Host anahtarı `StrictHostKeyChecking=accept-new` (temiz runner'da ilk bağlantı; eski
     action da host anahtarını doğrulamıyordu). scp adımı aynı action'la kaldı.
  4. **İmaj temizliği daraltıldı.** Eskiden `docker image prune -af` Pi'deki tüm projelerin kullanılmayan
     imajlarını siliyordu, bu yüzden önceki imaj geri dönüş anında yeniden indirilmek zorundaydı. Şimdi yalnız bu
     projenin canlı + geri dönüş etiketi dışındaki etiketleri ve dangling imajlar siliniyor. İki sürüm büyük ölçüde
     aynı katmanları paylaşır (taban + pip katmanı; fark `COPY . .`).
  5. **Yerel `latest` = canlıdaki.** Deploy, yerel `latest` etiketini canlıdaki imaja taşır. Böylece etiketsiz compose
     komutları (systemd trainer, elle `up`) geri dönüş sonrasında da canlı sürümü alır. GHCR'ın `latest`'i derlemeyle
     ilerlemeye devam eder; Pi'de `compose pull` yapılmamalı (ops.md).
  6. **İlk etiketli deploy için `predeploy`.** `.deploy_state` yokken çalışan imajlar `predeploy` olarak etiketlenir;
     ilk deploy da geri dönebilir.
  7. **"Model varsa"** Redis'te `segfc:meta` olup olmamasıyla ölçülüyor: API'nin meta'yı sunup sunamadığına doğrudan
     bakar, segment tahmini kapalıyken yanlış düşmez.
  8. **Telegram yerine monitor alarmı.** Deploy doğrudan bildirim atmıyor. `deploy_rollback` AlertManager'dan geçer,
     bildirim kanalı açılınca Telegram'a da gider.

- **Yeni env değişkenleri:** yok. `IMAGE_TAG` compose değişkeni, `deploy.sh` verir (boşsa `latest`).
- **Migration'lar:** yok.

- **Test çıktısı:**
  - `pytest tests/unit`: 625 passed (`LC_ALL=C` ve `LANG=C.UTF-8`).
  - `pytest tests/integration -m integration`: 40 passed.
  - ruff (F, E9, B) temiz.
  - actionlint 1.7.12 (Docker imajı; `run:` blokları shellcheck 0.11.0 ile) `deploy.yml`'de temiz.
  - shellcheck `deploy/deploy.sh` temiz.
  - Yeni testler:
    - `test_deploy_script.py`, sahte docker + python3 ile senaryolar: başarı, smoke / up / worker hatasında geri
      dönüş, geri dönüş de başarısız, ilk deploy `predeploy`, hedef yok, çekme hatası, trainer bekleme, aynı etiketi
      yeniden deploy, veri yaşı gevşetme + meta, bozuk argümanlar.
    - `test_deploy_smoke.py` gerçek yerel HTTP sunucusuna karşı.
    - `test_compose_prod.py`: digest, etiket, loopback, workflow sözleşmeleri.
    - `deploy_rollback` kontrolü ve monitor durumu.
  - `test_deploy_*` ve `test_compose_prod` macOS bash 3.2'de ve Linux bash 5.2'de (trixie imajı, flock var) 31/31
    geçti.

- **Kabul kriterleri kanıtı:**
  - **İmajlarda sır yok (7.1).** Yayınlanan imajlar çekilemedi (yerel gh token'ında `read:packages` yok); bunun
    yerine `origin/main`'in (`41c7ce4`) `git archive` kopyasından CI ile aynı bağlamla derlenip tarandı:
    - **api:** `/app`, `/root`, `/home`, `/opt` altında `.env*`, `*.pem`, `*.key`, `id_rsa*`, `rclone.conf`,
      `.netrc`, `.git` yok. Özel anahtar, GitHub / AWS / Slack / OpenAI token, Telegram bot token'ı, B2 anahtarı,
      JWT, healthchecks ping URL'si desenlerinde eşleşme yok. Ortamda yalnız Python taban imajının değişkenleri
      (`GPG_KEY` Python sürüm imzalama anahtarının açık parmak izi). `docker history`'de ARG/sır yok.
    - **frontend:** son katman yalnız `dist` (index.html, bir JS, bir CSS, svg'ler; source map yok) +
      `nginx.conf` + nginx tabanı. Derleme argümanlarına konan işaretli değerler yalnız JS paketinde; imaj
      ortamında ve geçmişinde VITE değişkeni yok.
    - **Repo:** public; api imajının içeriği zaten git'te açık.
  - **Digest'ler (7.2):** `docker buildx imagetools inspect` ile `2.29.1-pg16` → `sha256:252a443e…`,
    `7.4.10-alpine` → `sha256:e7723ff7…`; ikisi de Pi'den gelen RepoDigest'le aynı. Aynı gün `latest-pg16` artık
    `sha256:753531ae…`'yi gösteriyordu: sabitlemeseydik bir sonraki DB yeniden oluşturmada Pi sessizce yeni bir
    TimescaleDB alacaktı. Sabitlenen imaj 2.13.0 → 2.29.1 arasında 51 eklenti `.so`'su taşıyor, PostgreSQL 16.14
    (yükseltme prosedüründeki varsayım).
  - **Uçtan uca deploy (yerel, Docker-in-Docker).** Gerçek prod compose ve `deploy.sh`, ayrı bir daemon'da
    (geliştirme konteynerlerine dokunmamak için). İmajlar `origin/main`'den; `sha-bbbbbbb` = api `main.py`'si
    silinmiş bozuk imaj; `sha-ccccccc` = bu dalın monitor kodu eklenmiş imaj:

    | Adım | Sonuç |
    |---|---|
    | Etiketsiz `up` (eski düzen) → `deploy.sh sha-aaaaaaa` | ok; çalışan imajlar `predeploy`, state `current=sha-aaaaaaa previous=predeploy`, `deploy:last` ok (TTL 7776000). TimescaleDB/Redis yeniden başlamadı, yalnız migrate/api/worker/frontend yeniden oluştu |
    | `deploy.sh sha-bbbbbbb` | smoke 90 sn'de "health bağlantı yok" → `sha-aaaaaaa`'ya dönüş, smoke "health 200, data_age 47 sn"; çıkış 1, `deploy:last` `rolled_back`, yerel latest = sha-aaaaaaa |
    | `deploy.sh sha-ccccccc` → yine `sha-bbbbbbb` | ok; sonra `sha-ccccccc`'ye dönüş. Sonraki monitor turu: `ALARM [warning] deploy_rollback: Son deploy geri döndürüldü — sha-bbbbbbb: smoke test geçmedi; sha-ccccccc etiketine dönüldü` |
    | Tatbikat: `sha-aaaaaaa` (önceki) → `sha-ccccccc` (en son), `workflow_dispatch` | ikisi de ok, state `current=sha-ccccccc previous=sha-aaaaaaa`; monitor: `ALARM düzeldi deploy_rollback` |
    | Trainer `compose run` ile açıkken `TRAINER_WAIT_MINUTES=0` | "trainer 0 dk sonra hâlâ çalışıyor; deploy yapılmadı" |
    | Trainer açıkken `up -d --remove-orphans` | trainer konteyneri çalışmaya devam etti |

    Bu denemede imajlar arasında şema farkı yoktu; DB-ileride migrate toleransı Faz 7a'da dev DB'de
    (`alembic_version=0099` → uyarı + exit 0) denendi.

- **Canlıya alırken yapılacak tek seferlik işler** (sırası PR açıklamasında, komutlarla):
  1. **Merge'den önce:** `traffic-api` ve `traffic-frontend` paketlerini public yap, anonim çekmeyi doğrula. Pi'de
     `docker logout ghcr.io` (kalan PAT kimliği, PAT silinince anonim çekmeyi bozar).
  2. **Merge:** ilk deploy `predeploy`'u etiketler. TimescaleDB ve Redis konteynerleri bir kez yeniden oluşur (imaj
     satırı değişti, imaj aynı); DB'nin kapanış payı 2 dk.
  3. **Deploy sonrası kontroller:** `.deploy_state`, `deploy:last`, portların 127.0.0.1'de olması, 8001/8002'ye
     dışarıdan erişilememesi, eklenti/Redis sürümü.
  4. **`GHCR_PAT` ve `GHCR_USERNAME` secret'larını sil, PAT'i iptal et.** Pi `.env`'inde
     `SECRET_EXPIRY_GHCR_PAT` varsa sil.
  5. **Geri dönüş tatbikatı (kabul kriteri):** `workflow_dispatch` ile `.deploy_state`'teki `previous` etikete dön,
     smoke testi geçsin, sonra en son etikete ileri git.

- **Açık kalan riskler:**
  - **Smoke testi sırasında başlayan TKM kesintisi.** Deploy öncesi taze, 5 dk'lık pencerede bayatlarsa deploy geri
    döner, dönüşün smoke testi de düşer → `rollback_failed` critical (site önceki sürümde çalışıyor olabilir).
    Özetteki `SMOKE FAIL … data_age_seconds …` satırı ayırt ettirir. Olasılık düşük.
  - **İlk deploy'da DB yeniden başlar** (madde 2). Sonraki deploy'larda başlamaz.
  - **Host anahtarı TOFU** (eskisiyle aynı güvenlik düzeyi). İstenirse `RPI_HOST_KEY` ile sabitlenebilir; 7c'de
    değerlendirilir.
  - **Elle çalıştırılan `deploy.sh`** Pi'deki son kopyalanan sürümdür (her deploy yeniler).
  - **Geri dönüş şemayı geri almaz** (tasarım gereği). Eski kod yeni şemayla çalışır, çünkü migration'lar yalnız
    ekleme yapar.
- **Review eki (PR #24, 2026-12-22): SSH kopması.** Bağlantı koparsa betik yarıda kalabiliyordu: `up -d` yeni
  etiketle bitmiş, smoke test / geri dönüş / `state_write` yapılmamış.
  - **Değişiklik:** istenen `trap '' HUP` `trap '' HUP PIPE` olarak eklendi. Çıktı `tee` ile `.deploy.log`'a da
    yazılıyor; GNU tee `--output-error=warn-nopipe` bağlantı kopunca yalnız dosyaya yazmaya devam eder.
  - **Neden yalnız HUP yetmedi (plandan sapma):** deploy.yml `ssh`'ı pty'siz çağırıyor. Pty'siz oturumda kopma
    SIGHUP getirmez; betiği kapanan stdout'a ilk yazıştaki SIGPIPE öldürür. Yalnız HUP yok sayılırsa betik kendi
    yazdığı satırda ya da docker compose'un ilerleme çıktısında yine ölürdü. Bu, macOS ve Linux'ta okuyucusu
    kapanan boruya yazan bir betikle denendi.
  - **Testler:**
    - Smoke sırasında süreç grubuna SIGHUP; smoke sırasında stdout okuyucusunun kapanması. İkisinde de çıkış 0,
      `.deploy_state` + `deploy:last` + `.deploy.log` yazılı.
    - Korumasız bir betiğin aynı koparmada öldüğünü gösteren kontrol testi.
    - Mutasyon: yalnız `trap '' HUP`, tee yok → iki test de düştü.
    - macOS bash 3.2 / BSD tee ve Linux bash 5.2 / GNU tee 9.7'de 34/34; shellcheck temiz.
  - **Belge:** ops.md "Workflow kırmızı ama Pi'de deploy sürmüş olabilir".
- `/pr-review` çalıştırılmadı (kişisel repo; Teamfluencer kuralı geçerli değil).
