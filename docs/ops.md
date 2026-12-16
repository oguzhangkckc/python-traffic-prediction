# İşletim notları — izleme ve alarm

Bu sayfa, sistemin kendi kendine çalışırken sorunları nasıl haber verdiğini ve bunun için
**bir kez elle** yapılması gereken kurulumu anlatır. Kod tarafı: `src/infrastructure/notify/`,
`src/services/monitor_worker.py`, `src/services/monitor_checks.py`.

## Nasıl çalışır

| Bileşen | Ne yapar |
|---|---|
| `monitor_system` (her 5 dk, :02/:07/…) | Kontrolleri çalıştırır, alarm üretir/kapatır, `/health` için `monitor:status` yazar, healthchecks.io'ya ping atar |
| `daily_summary` (06:00 UTC = 09:00 İstanbul) | Son 24 saatin tek mesajlık özeti |
| Job heartbeat | Her job'un son başarısı/hatası Redis'te: `job:last_ok:<ad>`, `job:last_err:<ad>` |
| `/api/v1/health` | DB/Redis + `data_age_seconds`, `archive_backlog_hours`, `open_alerts`, `jobs`. Veri 10 dk'dan eskiyse `status="degraded"` |
| healthchecks.io | Pi ya da worker tamamen ölürse (içeriden mesaj atılamaz) dışarıdan haber verir |
| UptimeRobot | Site/API erişilemezse ve SSL sertifikası bitmek üzereyse haber verir |

Alarm kuralları:
- Aynı alarm `warning` ise en fazla 6 saatte bir, `critical` ise en fazla 1 saatte bir tekrar
  gönderilir (`NOTIFY_WARNING_REPEAT_HOURS`, `NOTIFY_CRITICAL_REPEAT_HOURS`).
- Seviye yükselirse (warning → critical) beklemeden gönderilir.
- Koşul düzelince "✅ Düzeldi: … (süre: X dk)" gelir ve alarm kapanır.
- Telegram geçici olarak ulaşılamazsa alarm bir sonraki turda (5 dk sonra) yeniden denenir.
  Bir alarm 30 dk boyunca hiçbir kanala iletilemezse (token iptal, bot silinmiş…) healthchecks.io
  "down" olur ve e-postasında hangi alarmların iletilemediği yazar (aşağıda).
- E-posta kanalı kullanıcı/şifre ile yalnız şifreli bağlantıda (465/SSL ya da STARTTLS) oturum
  açar; sunucu STARTTLS sunmuyorsa mesaj gönderilmez ve logda hata görünür.
- Bildirim kanalı tanımlı değilse sistem hatasız çalışır; alarmlar yalnızca loglanır.

## Tek seferlik kurulum

### 1. Telegram botu
1. Telegram'da **@BotFather** → `/newbot` → isim ver → verdiği token'ı sakla.
2. Bota bir mesaj yaz (ya da botu bir gruba ekle ve grupta bir mesaj yaz).
3. `https://api.telegram.org/bot<TOKEN>/getUpdates` adresini tarayıcıda aç;
   `"chat":{"id": …}` değeri chat id'dir (grupsa eksi ile başlar).
4. Pi'deki `.env`'e ekle ve worker'ı yeniden başlat:
   ```
   NOTIFY_TELEGRAM_BOT_TOKEN=<token>
   NOTIFY_TELEGRAM_CHAT_ID=<chat id>
   ```
5. Doğrulama: worker loglarında "Bildirim kanalı tanımlı değil" uyarısı **olmamalı**; en geç
   ertesi sabah 09:00'da günlük özet gelir. Hemen denemek için:
   ```
   docker compose -f docker-compose.prod.yml exec worker python -c "import asyncio; from config.settings import get_settings; from src.infrastructure.notify import build_notifier; print(asyncio.run(build_notifier(get_settings().notify).send('Test mesajı')))"
   ```
   `True` yazmalı ve mesaj gelmeli.

> `.env`'de değerin yanına aynı satırda yorum yazma (`KEY=   # açıklama`): python-dotenv yorumu
> değer olarak okur. Yorumu ayrı satıra yaz.

### 2. healthchecks.io (dış ölü adam anahtarı — zorunlu)
1. https://healthchecks.io → ücretsiz hesap → **Add Check**.
2. **Schedule**: Simple → **Period 5 minutes**, **Grace 15 minutes**.
3. **Integrations** → Telegram → healthchecks.io botunu aynı sohbete bağla.
4. Check'in ping URL'sini (`https://hc-ping.com/<uuid>`) Pi'deki `.env`'e ekle:
   ```
   HEALTHCHECK_PING_URL=https://hc-ping.com/<uuid>
   ```
5. Worker'ı yeniden başlat; healthchecks.io panelinde 5 dk içinde "up" görünmeli.

Davranış: her monitor turunda `<url>`'ye GET atılır. Şu iki durumda bunun yerine `<url>/fail`'e
POST atılır (healthchecks.io "down" gösterir) ve gövdede kısa sebep olur (en fazla 1 KB;
healthchecks.io bunu bildiriminde gösterir):
- açık bir `critical` alarm var → `Açık critical alarm: <başlıklar>`;
- bir alarm üretildi ama 30 dk'dır hiçbir kanala iletilemedi → `N alarm iletilemedi: <anahtarlar>`.
  Bildirim kanalı hiç tanımlı değilse (no-op) bu durum oluşmaz.

Pi kapanırsa / worker ölürse ping kesilir ve 15 dk toleranstan sonra healthchecks.io Telegram'a
haber verir. Telegram'ın kendisi bozulduğunda da haber alabilmek için healthchecks.io'da e-posta
bildirimini de açık tut.

### 3. UptimeRobot (site + SSL)
1. https://uptimerobot.com → ücretsiz hesap → **Add New Monitor**.
2. Tip **HTTP(s)**, URL `https://traffic.oguzhangokcekoca.com/api/v1/health`, aralık 5 dk.
3. İsteğe bağlı: **Keyword** monitörü ile yanıtta `"status":"healthy"` ara — veri durduğunda
   da (degraded) haber verir.
4. Monitör ayarlarında **SSL certificate expiry** bildirimini aç (ör. 14 gün kala).
5. Alert contact olarak e-posta ya da Telegram ekle.

### 4. Sır son kullanma tarihleri
Süreli her sır için Pi'deki `.env`'e bir satır ekle (değer sır değil, yalnızca tarih):
```
SECRET_EXPIRY_GHCR_PAT=2027-03-01
SECRET_EXPIRY_B2_KEY=2027-06-30
```
30 gün kala `warning`, 7 gün kala `critical`. Sırrı yenileyince tarihi güncelle.

## Alarm anahtarları

| Anahtar | Seviye | Anlamı / ilk bakılacak yer |
|---|---|---|
| `data_stale` | critical | `segment_traffic`'e 10 dk'dır yeni kayıt yok. Worker logu (`collect_segment_traffic`), TKM erişimi, DB |
| `tkm_frozen` | warning | TKM cevap veriyor ama `Date` alanı 20 dk'dır değişmiyor (kaynak donmuş) |
| `tkm_schema` | critical | Kayıt sayısı son 24 saatin medyanının yarısının altında ya da parse edilemeyen kayıt > %5 (API formatı değişmiş olabilir) |
| `job_stale:<job>` | warning / critical | Job `max_silence` süresince başarıyla bitmedi (2 katında critical). `job:last_err:<job>` son hatayı, `job:failing_since:<job>` ilk başarısızlığı tutar. Job başarısız oluyorsa sessizlik son başarıdan ölçülür, worker yeniden başlatmaları sıfırlamaz; başarısızlık kaydı yokken (ör. uzun kesinti sonrası açılış) worker açılışından ölçülür |
| `archive_failed` | warning | `archive_state`'te `failed` saat var |
| `archive_backlog` | warning (6 sa) / critical (72 sa) | En eski arşivlenmemiş saat çok geride. rclone/B2 erişimi |
| `archive_retry` | critical | Arşivlenmemiş bir saat 3'ten fazla denendi |
| `disk` | warning (%80) / critical (%90) | Disk doluyor; mesajda veritabanı boyutu da yazar |
| `predictions_stale` | warning | Lokasyon tahminleri 2 saattir üretilmiyor |
| `predictions_degraded` | warning | Eşlemesi olan lokasyonlarda son gerçek ölçüm `PREDICTION_MAX_DATA_AGE_HOURS`'tan (3 sa) eski; tahminler degraded üretiliyor. Mesaj etkilenen lokasyonları listeler (lokasyon başına ayrı alarm yok). Aşağıdaki "Canlı lokasyon verisi" bölümü |
| `secret_expiry:<AD>` | warning (30 gün) / critical (7 gün) | Sırrın süresi doluyor |
| `check_error:<kontrol>` | warning | İzleme kontrolünün kendisi hata verdi (worker logunda traceback) |
| `calendar_package` | warning | `holidays` paketi gelecek yıl için Ramazan/Kurban Bayramı döndürmüyor ya da hiç yüklenemiyor. Aşağıdaki "Takvim" bölümü |

Açık alarmları görmek: `curl -s https://traffic.oguzhangokcekoca.com/api/v1/health` →
`open_alerts`; ayrıntı için Redis'te `alert:state:*` anahtarları.

## Takvim (tatiller ve istisnalar)

Tatillerin tek kaynağı `src/data/preprocessors/holiday_calendar.py`. Resmi tatiller ve dini
bayramlar `holidays` paketinden yıl yıl otomatik hesaplanır; CSV ya da yıllık bakım gerekmez.

- **TATİL özelliği** (12 lokasyon modeli) = resmi tatil ∪ Ramazan/Kurban arifesi. 28 Ekim yarım
  gündür ama TATİL sayılmaz (modeller böyle eğitildi).
- **Elle istisna:** hükümetin sonradan ilan ettiği köprü günü / idari izin ya da paketin yanlış
  tahmin ettiği bayram günü için admin paneli → sol menü **Ayarlar → Takvim istisnaları**.
  Tür: `holiday` (tam gün tatil), `half_day` (yarım gün), `workday` (paket tatil dese de iş günü).
  Aynı tarihe yeniden kayıt mevcut istisnayı günceller.
  - API'de kayıt/silme anında geçerli olur; worker'da en geç bir saat içinde
    (`refresh_calendar_overrides` job'u, her saat :05) ya da worker yeniden başlayınca.
  - Aynı işlem API ile (JWT `POST /api/v1/admin/login`'den):
    ```bash
    curl -s -X POST https://traffic.oguzhangokcekoca.com/api/v1/admin/calendar-overrides \
      -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
      -d '{"date": "2027-01-02", "kind": "holiday", "note": "idari izin"}'
    curl -s -X DELETE https://traffic.oguzhangokcekoca.com/api/v1/admin/calendar-overrides/2027-01-02 \
      -H "Authorization: Bearer $TOKEN"
    ```
  - Tablo boşken sistem tamamen paketle çalışır; tablo okunamazsa son yüklenen istisnalarla
    (hiç yüklenmediyse istisnasız) devam eder.
- **`calendar_package` alarmı:** `requirements.txt` / `constraints.txt`'te `holidays` sürümünü
  yükselt (`pip index versions holidays`), imajı yeniden yayınla. Acil durumda o yılın bayram
  günlerini istisna olarak gir. Paket ileri yılların bayramlarını "(tahmini)" olarak verir;
  Diyanet ilanı farklıysa yine istisnayla düzelt.

## Canlı lokasyon verisi (TKM → saatlik ölçüm → tahmin)

12 lokasyon modeli lag özelliklerini `traffic_measurements`'tan okur. Bu tablo canlıda TKM segment
hızlarından doldurulur (`source='tkm_segment'`, `vehicle_count` boş). Lokasyon ↔ segment eşlemesi
`traffic_locations.segment_ids` / `segment_bearing` / `mapping_updated_at` kolonlarındadır
(migration 0017; eşlemesi olmayan lokasyonlar `/health`'te `unmapped_locations` altında görünür).

| Job | Zaman (UTC) | Ne yapar |
|---|---|---|
| `aggregate_segment_bins` | :01/:16/:31/:46 | `segment_traffic` → `segment_traffic_15m` (son 2 bin) |
| `materialize_location_measurements` | her saat :05 | Son 2 tam saat: segment başına 15 dk bin → segmentlerin ortalaması → saatin bin ortalaması. 2'den az geçerli bin olan saat yazılmaz. `csv_seed` satırlarının üzerine yazmaz |
| `generate_predictions` | her saat :07 | :05'te yazılan saati lag olarak kullanır |
| `backfill_location_measurements` | her saat :25 | Son 8 günde eksik saatleri sırayla `segment_traffic_15m` → bin deposu (`SEGFC_BINS_DIR`) → B2 ham arşivinden doldurur. Çalıştırma başına en fazla 1 gün B2'den |
| `export_daily_segment_bins` | 00:40 | Depoda olmayan son günlerin 15 dk özetlerini bin deposuna yazar (backfill'in ve Faz 5 eğitiminin kaynağı) |
| `location_startup_catchup` | worker açılışında (kuyruğa atılır) | 15 dk özet catch-up'ı (son bin'den, en fazla 24 sa) + son 48 saatin materialize'ı. Açılışı bloklamaz; logda `Açılış catch-up bitti: {...}` |

**B2'den backfill:** yalnız `ARCHIVE_ENABLED=true` ve `ARCHIVE_B2_REMOTE` doluyken, günün bitişinden
2 saat sonra denenir. Ham parquet'ler `SEGFC_TMP_DIR` altına iner (DuckDB `SEGFC_DUCKDB_MEMORY_LIMIT`,
`SEGFC_DUCKDB_THREADS`), iş bitince klasör silinir. Redis'te `backfill:b2_tried:<YYYY-MM-DD>`:
başarıda istatistik JSON'u (10 gün; o gün tekrar çekilmez), hatada `error:<Tür>` (6 saat sonra
yeniden denenir).

**Degraded mod:** son gerçek ölçüm `PREDICTION_MAX_DATA_AGE_HOURS`'tan eskiyse (ya da hiç yoksa)
tahmin seasonal fallback ile üretilir, güven 0.3, API yanıtında `degraded: true`. Tahminler artık
hiçbir durumda lag olarak geri beslenmez. `predictions_degraded` alarmında ilk bakılacaklar:
`materialize_location_measurements` / `aggregate_segment_bins` heartbeat'leri, `data_stale` alarmı,
`segment_traffic_15m`'de ilgili segmentlerin son bin'i.

Elle araçlar (backfill idempotent, rapor salt okunur):
```bash
# Bir aralığı elle doldur (B2 varsayılan kapalı; --b2-days N ile en fazla N gün)
python -m src.scripts.backfill_location_measurements --from 2026-12-08 [--to 2026-12-16] [--b2-days 1]
# TKM saatlik ölçüm vs model seasonal_mean farkı (salt okunur; Faz 5 yeniden eğitim kararı için)
python -m src.scripts.source_diff_report --days 7
```
