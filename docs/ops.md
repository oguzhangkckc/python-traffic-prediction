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
SECRET_EXPIRY_B2_KEY=2027-06-30
SECRET_EXPIRY_CARTO_API_KEY=2027-01-15
```
30 gün kala `warning`, 7 gün kala `critical`. Sırrı yenileyince tarihi güncelle. GHCR paketleri public olduğundan
(Faz 7.1) deploy PAT kullanmaz; `.env`'de `SECRET_EXPIRY_GHCR_PAT` kaldıysa sil.

### 5. Admin kimlik bilgileri

`ADMIN_CREDENTIALS_ENFORCE=true` iken api, `ADMIN_PASSWORD` ve `ADMIN_JWT_SECRET`'ı her girişte ve her admin
isteğinde denetler (Faz 7.4). Prod'da `docker-compose.prod.yml` bunu api ve worker'a `"true"` olarak verir
(`.env`'deki değeri ezer). Varsayılanı `false`: dev'de kontrol yok. `APP_ENV`'e bakılmaz. Pi'deki değeri
belirsiz, `production` da logları JSON'a çevirir. Değer boşsa, bilinen bir varsayılandaysa (`admin123`,
`change-me-in-production-32bytes!!`, `.env.example`'daki `change-me`) ya da zayıfsa (parola < 12 karakter,
JWT secret < 32 bayt):
- `/admin/login` ve token isteyen admin uçları **503** döner. Mesaj hangi değişkenin neden reddedildiğini
  yazar, değeri yazmaz. Panelin giriş ekranında bu mesaj görünür.
- Varsayılan JWT secret'la imzalanmış (taklit) token da reddedilir.
- Sitenin geri kalanı (harita, tahminler, `/health`) etkilenmez.
- Monitor `admin_credentials` critical alarmı verir ve sorun sürdükçe açık kalır.

Kontrolü api yapar ve sonucu açılışta ve saatte bir Redis'e yazar (`security:admin_credentials`, 3 sa TTL,
yalnız sorun metinleri). Monitor bunu okur: `.env` düzeltilip yalnız api yeniden oluşturulsa da alarm düzelir.
Api raporu yoksa worker kendi ortamını değerlendirir.

Önce durumu gör (değer yazdırılmaz; çıktı yalnız sorun listesi ya da `tamam`):
```bash
cd /home/www/traffic-prediction
docker exec traffic_api printenv ADMIN_CREDENTIALS_ENFORCE      # true beklenir (compose verir)
docker exec traffic_api python -c "from config.settings import get_settings as g; from src.services.admin_credentials import settings_problems as p; print(p(g()) or 'tamam')"
```

Değerleri sohbete ve kabuk geçmişine düşürmeden değiştirmek. Komutlar değeri içermez; değer yalnız kabuk
değişkeninde ve `.env`'de durur. Kabuk geçmişine `NEW_PW=$(openssl …)` metni girer, üretilen değer girmez.
```bash
cd /home/www/traffic-prediction
cp -p .env ".env.bak.$(date +%F)" && chmod 600 ".env.bak.$(date +%F)"
grep -q '^ADMIN_PASSWORD=' .env || echo 'ADMIN_PASSWORD=' >> .env
grep -q '^ADMIN_JWT_SECRET=' .env || echo 'ADMIN_JWT_SECRET=' >> .env
NEW_PW=$(openssl rand -base64 18)               # 24 karakter; + ve / içerebilir (sed ayırıcısı |)
NEW_JWT=$(openssl rand -hex 32)                 # 64 karakter = 64 bayt
sed -i "s|^ADMIN_PASSWORD=.*|ADMIN_PASSWORD=${NEW_PW}|; s|^ADMIN_JWT_SECRET=.*|ADMIN_JWT_SECRET=${NEW_JWT}|" .env
unset NEW_PW NEW_JWT
grep -c '^ADMIN_PASSWORD=.\{12,\}$' .env      # 1 beklenir (değeri yazdırmaz)
docker compose -f docker-compose.prod.yml up -d --force-recreate api
docker exec traffic_api python -c "from config.settings import get_settings as g; from src.services.admin_credentials import settings_problems as p; print(p(g()) or 'tamam')"
```
- **Parolayı öğrenmek:** `sed -n 's/^ADMIN_PASSWORD=//p' .env` değeri yalnız terminale yazar. Parola
  yöneticisine kopyala; sohbete, issue'ya ya da PR'a yapıştırma.
- **Kendi parolanı vermek:** `NEW_PW=$(openssl …)` yerine `read -rs NEW_PW` ile parola yöneticisinden yapıştır.
  Ekrana yansımaz, geçmişe girmez.
- **JWT secret değişince:** açık admin oturumları geçersizleşir, yeniden giriş gerekir.
- **Worker:** `.env`'i okur ama raporu api yazdığı için yeniden oluşturmak gerekmez. Bir sonraki deploy zaten
  hepsini yeniden oluşturur.
- **Doğrulama:** her şey tamamsa yedeği sil: `rm ".env.bak.$(date +%F)"`.
- **Değerin yanına aynı satırda yorum yazma:** python-dotenv yorumu değere katar.
- **`APP_ENV`:** admin kontrolünü etkilemez, yalnız log biçimini belirler (`production` → JSON;
  `src/infrastructure/logging/setup.py`). Logları grep ile okuyabilmek için Pi'de development kalabilir.

## Alarm anahtarları

| Anahtar | Seviye | Anlamı / ilk bakılacak yer |
|---|---|---|
| `data_stale` | critical | `segment_traffic`'e 10 dk'dır yeni kayıt yok. Worker logu (`collect_segment_traffic`), TKM erişimi, DB |
| `tkm_frozen` | warning | TKM cevap veriyor ama `Date` alanı 20 dk'dır değişmiyor (kaynak donmuş) |
| `tkm_schema` | critical | Kayıt sayısı son 24 saatin medyanının yarısının altında ya da parse edilemeyen kayıt > %5 (API formatı değişmiş olabilir) |
| `job_stale:<job>` | warning / critical | Job `max_silence` süresince başarıyla bitmedi (2 katında critical). `job:last_err:<job>` son hatayı, `job:failing_since:<job>` ilk başarısızlığı tutar. Job başarısız oluyorsa sessizlik son başarıdan ölçülür, worker yeniden başlatmaları sıfırlamaz; başarısızlık kaydı yokken (ör. uzun kesinti sonrası açılış) worker açılışından ölçülür |
| `archive_failed` | warning | DB'de verisi duran saatlerden `failed` olan var. Arşivleyici 1, 2, 4 … 24 saat arayla yeniden dener, yeni saatleri bekletmez |
| `archive_backlog` | warning (6 sa) / critical (72 sa) | DB'de verisi duran, arşivlenmemiş en eski saat çok geride. Verisi silinmiş ve `lost` saatler bu hesaba girmez. rclone/B2 erişimi, `b2_access` |
| `archive_retry` | critical | DB'de verisi duran arşivlenmemiş bir saat 3'ten fazla denendi |
| `archive_recovery_pending` | warning | DB'de verisi kalmamış ama B2'ye yüklenmemiş saat var. `recover_archive` (her saat :50) yerel kopyadan yükler; sha256'sı tutmayan yerel kopya okunup satır sayısı tutuyorsa yenilenip yüklenir, tutmuyorsa `_quarantine/`'e taşınır. Aşağıdaki "Arşiv" bölümü |
| `archive_backstop_blocked` | critical | `ARCHIVE_BACKSTOP_DAYS`'ten (10 gün) eski bir saat ne B2'de doğrulanmış ne de geçerli yerel kopyası var; DB'den silinmiyor, disk dolabilir. Arşivleyici ve kurtarma logları, `b2_access` |
| `archive_drop_chunks` | warning | "drop_chunks başarısız; disk geri kazanılmıyor": `cleanup_archived_data` (ya da disk acil durum yolu) chunk'ları düşüremedi. Satırlar DELETE ile yine silinir ama 1 saatlik chunk dosyaları kalır, DB küçülmez; job başarısız sayılır (`job_stale:cleanup_archived_data`). Mesajda Postgres hatası var. İlk başarılı drop'ta düzelir, biriken boş chunk'lar da o turda düşer. Aşağıdaki "Chunk durumu" |
| `archive_chunks` | warning | `segment_traffic`'in en eski chunk başlangıcı `ARCHIVE_RETENTION_HOURS` + 48 saatten eski: chunk'lar birikiyor. Sebep ya drop_chunks (`archive_drop_chunks`) ya da arşivin geride kalması (`archive_backlog`). `monitor:status` → `segment_traffic_chunks`, `segment_traffic_oldest_chunk`. Aşağıdaki "Chunk durumu" |
| `b2_access` | warning / critical | 6 saatte bir: yükleme remote'unda listeleme ya da indirme remote'undan son saatlik `manifest.json` başarısız (30 sn). Mesaj hangi yolun düştüğünü ve hatanın sınıfını yazar: **yetki** (401, `bad_auth_token`, `InvalidAccessKeyId`, listeleme de reddediyorsa gövdesiz 403) → critical "B2 anahtarı reddedildi", anahtarı yenile (aşağıda "Remote'u container'a ekleme / anahtarı yenileme"); **kota** ("cap exceeded", listeleme çalışırken gövdesiz 403) → warning "B2 günlük kotası doldu (00:00 UTC'de sıfırlanır; Caps & Alerts)", iki 00:00 UTC sıfırlamasından sonra da sürüyorsa critical; **ağ** → "B2'de yeni bir alan adı engellenmiş olabilir". Arşiv turu kota/yetki hatasında durunca kontrol bir sonraki monitor turuna öne çekilir. Aşağıdaki "B2 hata sınıfları" |
| `restore_drill_stale` | warning | Son başarılı geri yükleme tatbikatı 8 günden eski (hiç yoksa izlemenin başladığı andan). Aşağıdaki "Geri yükleme tatbikatı" |
| `restore_drill_skipped` | warning | Tatbikat 3 gün üst üste atlandı (indirme yolu kapalı: kota / yetki / ağ). Mesaj son nedeni yazar |
| `disk` | warning (%80) / critical (%90) | Disk doluyor; mesajda veritabanı boyutu da yazar |
| `disk_forecast` | warning | "Disk dolma tahmini": günlük disk örneklerinin (son 14 gün, en az 4 gün; `monitor:disk_daily:<gün>`, 15 gün TTL) doğrusal eğilimi 14 gün içinde %90'a ulaşıyor. Mesaj günlük artışı, tahmini tarihi ve veritabanının günlük büyümesini yazar. Disk zaten %90'daysa `disk` critical verdiği için susar. Örnekler `monitor:status` → `disk_daily`. Büyüyen tabloya bak: aşağıdaki "Saklama süreleri", `archive_chunks` |
| `worker_memory` | warning (%70) / critical (%85) | Worker konteynerinin cgroup belleği (`memory.current` − `inactive_file`, `docker stats` ile aynı tanım) / `memory.max`. Page cache'in geri kazanılabilir kısmı sayılmaz, yoksa parquet yazan worker sınırı yalancı doldururdu. Sınırda konteyner OOM ile ölür (önce retrain alt süreci). Yerel gün başına tepe değer `monitor:worker_mem_peak:<gün>` (8 gün TTL; 5 dk'lık örneklerin en büyüğü), son 7 gün `monitor:status` → `worker_memory.peaks_mb`. Aşağıdaki "Bellek bütçesi (Pi)" |
| `archive_download_remote` | warning | `ARCHIVE_DOWNLOAD_REMOTE` boş (indirme `ARCHIVE_B2_REMOTE`'a düşer) ya da native `b2` tipinde bir remote'a işaret ediyor. Tip, B2 erişim kontrolüyle 6 saatte bir `rclone listremotes --long` ile okunur. Native b2 tek dosyayı f00X.backblazeb2.com'dan okur, o da BTK engelli: backfill, restore drill ve erişim kontrolü indiremez. Aşağıdaki "B2 indirme yolu" |
| `deploy_rollback` | warning / critical | "Son deploy geri döndürüldü": `deploy/deploy.sh` yeni etiketin smoke testi geçmediği için önceki etikete döndü (warning; site önceki sürümde). Geri dönüş de geçmediyse ya da dönülecek etiket yoksa critical. Kayıt Redis `deploy:last`; sonraki başarılı deploy kapatır. Aşağıdaki "Deploy ve geri dönüş" |
| `admin_credentials` | critical | "Admin kimlik bilgileri güvensiz; admin girişi kapalı": production'da `ADMIN_PASSWORD` / `ADMIN_JWT_SECRET` boş, varsayılan ya da zayıf. Admin girişi 503 döner, site etkilenmez. Yukarıdaki "Admin kimlik bilgileri" |
| `predictions_stale` | warning | Lokasyon tahminleri 2 saattir üretilmiyor |
| `predictions_degraded` | warning | Eşlemesi olan lokasyonlarda son gerçek ölçüm `PREDICTION_MAX_DATA_AGE_HOURS`'tan (3 sa) eski; tahminler degraded üretiliyor. Mesaj etkilenen lokasyonları listeler (lokasyon başına ayrı alarm yok). Aşağıdaki "Canlı lokasyon verisi" bölümü |
| `secret_expiry:<AD>` | warning (30 gün) / critical (7 gün) | Sırrın süresi doluyor |
| `check_error:<kontrol>` | warning | İzleme kontrolünün kendisi hata verdi (worker logunda traceback) |
| `calendar_package` | warning | `holidays` paketi gelecek yıl için Ramazan/Kurban Bayramı döndürmüyor ya da hiç yüklenemiyor. Aşağıdaki "Takvim" bölümü |
| `location_mapping:<KOD>` | critical | Lokasyonun bir segmenti `segment_geometry`'de yok ya da 24 saattir verisiz ve saklı yönle ±45°, ≤ 200 m içinde veri gelen aday yok. Eşleme silinmez; tahmin degraded'a düşer. Aşağıdaki "Eşleme koruması" |
| `location_mapping:_bulk` | critical | Aynı turda `LOCATION_GUARD_MAX_REMAPS`'ten (3) fazla lokasyon kırık: muhtemelen TKM ya da geometri sorunu; hiçbir eşleme değiştirilmedi. Mesaj kodları ve kayıp segmentleri listeler. Aşağıdaki "Eşleme koruması" |
| `location_swap:<GİDİŞ_KODU>` | warning | Kartal / Kumkapı: son 7 günde iki yönün de 24 sa tahmin MAE'si, ölçümler takaslanınca daha düşük. Gidiş/dönüş eşlemesi ters olabilir. Çiftin bir yönü TKM verisiyle yeniden eğitildiyse karar 2025 dedektör profiline göre verilir (model eşlenen yönü öğrendiği için tahmine karşı takas görünmez). Aşağıdaki "Eşleme koruması" |
| `retrain_failed` | critical | Haftalık model yeniden eğitimi 2 tur üst üste başarısız (genel hata ya da tüm lokasyonlar hata). Tek başarısız tur yalnız tek seferlik warning'dir. Aşağıdaki "Lokasyon modelleri" |
| `forecast_mae:<KOD>` | warning | Lokasyonun son 7 günlük canlı tahmin MAE'si (1/6/24 sa'ten biri) önceki 4 haftanınkinden %25 kötü (en az 72 / 168 eşleşen saat). Eşleme (`location_mapping:*`, `location_swap:*`), veri kaynağı ve son terfi edilen sürüm (`rollback_model --list`). Aşağıdaki "Lokasyon modelleri" |
| `segfc_model` | warning | "Segment tahmin modeli yok": `SEGFC_ARTIFACTS_DIR/LATEST` yok ya da gösterdiği sürümün `meta.json`'u yok; segment tahmin job'ları sessizce atlıyor. Artefaktı kopyalayıp `activate` edin. Aşağıdaki "Segment tahmini" |
| `segfc_trainer` | warning | "Segment trainer çalışmıyor": son başarılı aylık trainer turu 35 günden (`SEGFC_TRAINER_STALE_DAYS`) eski; hiç tur yoksa referans aktif artefaktın oluşturulma anı. Detayda son turun durumu (atlandı / hata) ve nedeni (ör. `geometri yok`, MemAvailable). Aşağıdaki "Aylık trainer" |
| `segfc_backup` | warning | "Segment modeli B2'ye yedeklenemedi": etkin sürümün manifest'i tutmuyor ya da yüklenen dosyaların boyutu / B2 SHA-1'i tutmuyor. Yedek 6 saat sonra yeniden denenir; ilk başarılı yedekte düzelir. Aşağıdaki "Segment tahmini" |
| `redis_memory` | warning (%70) / critical (%85) | Redis `used_memory` > `maxmemory`'nin %70'i (warning) ya da %85'i (critical). `volatile-lru` yalnız TTL'li anahtarları atar; heartbeat, alarm durumu, kesici ve backfill işaretleri de TTL'li olduğundan dolmadan bakın. Aşağıdaki "Redis belleği" |
| `redis_eviction` | critical | "Redis anahtar sildi (eviction)": `INFO stats` → `evicted_keys` önceki monitor turundan büyük. Atılan anahtar heartbeat, alarm durumu ya da B2 indirme kesicisi olabilir: o turdaki `job_stale` alarmları yanlış olabilir, kapatılmış B2 indirme yolu süresi dolmadan yeniden açılmış olabilir. Sayaç artmayı bırakınca bir sonraki turda (5 dk) düzelir. Aşağıdaki "Redis belleği" |

Tek seferlik olaylar (durum tutulmaz; tekrar ve "Düzeldi" mesajı yok):
- `B2 indirme yolu 24 saat kapatıldı` (warning): arka arkaya 2 rclone hatası (listeleme ya da indirme; ağ ya
  da sınıflanamayan). İndirilmiş günü işleme hatası sayılmaz.
- `B2 günü işlenemedi (rclone dışı hata)` (warning): backfill'in B2 günü rclone dışındaki bir adımda
  (özetleme / depoya yazma) düştü. Kesici açılmaz, gün 24 saat sonra yeniden denenir; mesaj hatanın sınıfını
  (ağ / diğer) ve hata metninde f00X host'u varsa BTK ipucunu yazar.
- `B2 günlük kotası doldu` (warning): indirme yolu bir sonraki 00:00 UTC'ye kadar kapalı;
  `B2 kotası iki sıfırlamadan sonra da dolu` (critical): kota 2 sıfırlamadan sonra da sürüyor.
- `B2 indirme anahtarı reddedildi` (critical): indirme yolu 24 saat kapalı; anahtarı yenile.
- `Geri yükleme tatbikatı başarısız` (critical): B2'den indirilen saat doğrulanamadı (sha256, okuma,
  satır sayısı, kolonlar ya da nesne yok); mesaj sorunları ve elle yeniden deneme komutunu yazar.
- `Arşivde kalıcı kayıp saatler` (warning): kurtarmanın `lost` işaretlediği aralıklar, tek mesajda.
- `Disk acil durumu: …` (warning; veri kaybolduysa critical).
- `Arşiv kurtarma — ilk tur (dry-run)` (bilgi).
- `Lokasyon eşlemesi değişti: <KOD>` (warning): `sync_location_segments` kayıp segmenti yenisiyle
  değiştirdi; mesaj eski → yeni ID'yi, uzaklığı ve açı farkını yazar.
- `Haftalık model yeniden eğitimi` (bilgi): lokasyon başına karar ve MAE'ler, "hava eksik" notları, süre,
  alt sürecin tepe belleği.
- `Model yeniden eğitimi alt süreci sonuçsuz bitti` (warning): spawn edilen yeniden eğitim süreci rapor
  göndermeden bitti; mesaj exit kodunu yazar (-9 = SIGKILL, büyük olasılıkla konteyner bellek sınırı).
  Worker etkilenmez. Aşağıdaki "Lokasyon modelleri"
- `Model yeniden eğitimi başarısız` (warning; 2. turda `retrain_failed` critical), `Model yeniden
  eğitiminde lokasyon hatası` (warning), `Model yedeği B2'ye yüklenemedi` (warning; terfi yine olur,
  yedek sonraki turda yeniden denenir).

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
(migration 0017 ilk 4 lokasyon, 0019 kalan 8 + 15 Temmuz düzeltmesi; eşlemesi olmayan lokasyon
olursa `/health`'te `unmapped_locations` altında görünür).

| Job | Zaman (UTC) | Ne yapar |
|---|---|---|
| `aggregate_segment_bins` | :01/:16/:31/:46 | `segment_traffic` → `segment_traffic_15m` (son 2 bin) |
| `materialize_location_measurements` | her saat :05 | Son 2 tam saat: segment başına 15 dk bin → segmentlerin ortalaması → saatin bin ortalaması. 2'den az geçerli bin olan saat yazılmaz. `csv_seed` satırlarının üzerine yazmaz |
| `generate_predictions` | her saat :07 | :05'te yazılan saati lag olarak kullanır |
| `backfill_location_measurements` | her saat :25 | Son 8 günde eksik saatleri sırayla `segment_traffic_15m` → bin deposu (`SEGFC_BINS_DIR`) → yerel arşiv kopyaları (`ARCHIVE_LOCAL_DIR`, çalıştırma başına en fazla 2 gün) → B2 indirme remote'undan (en fazla 1 gün; devre kesici açıkken hiç) doldurur |
| `export_daily_segment_bins` | 00:40 | Son 20 günde (bugün hariç) depoda olmayan günleri ve `segment_traffic_15m`'de olup depoda hiç bin'i olmayan saatleri bin deposuna ekler (birleştirerek; mevcut satırlar kalır). Kısalmış bir gün 15m retention'ı (21 gün) içinde kendiliğinden onarılır. Backfill'in ve Faz 5 eğitiminin kaynağı |
| `location_startup_catchup` | worker açılışında (kuyruğa atılır) | 15 dk özet catch-up'ı (son bin'den, en fazla 24 sa) + son 48 saatin materialize'ı. Açılışı bloklamaz; logda `Açılış catch-up bitti: {...}` |
| `sync_location_segments` | her gün 05:00 | Eşleme koruması + Kartal/Kumkapı yön takası kontrolü (aşağıda). Pazartesi 04:00 geometri senkronundan sonra koşar |

**Yerel arşivden ve B2'den backfill:** ikisi de günün bitişinden 2 saat sonra denenir (bugün ya da
oturmamış gün depoya hiç yazılmaz; elle koşulan `backfill_location_measurements` CLI'ı da aynı kurala uyar).
- **Bin deposu asla kısalmaz.** Fetcher'lar günü üzerine yazmaz, mevcut günle birleştirir
  (`BinStore.merge_day`): aynı (segment, bin) zaten varsa depodaki satır kalır. Yalnız
  `segment_forecast.cli ingest` / `ingest-b2`'nin açık `--overwrite`'ı günü değiştirir.
- Yerel kopyası olan gün (`ARCHIVE_LOCAL_DIR`, verified saatler 35 gün tutulur) indirme olmadan
  özetlenir; yalnız hâlâ eksik saatlerden biri yerel kopyada olup depoda yoksa denenir (yerel
  kopyalar Faz 4a'dan beri var ve çoğu gün kısmi). Redis işareti `backfill:local_tried:<YYYY-MM-DD>`.
- B2 yolu yalnız `ARCHIVE_ENABLED=true` ve indirme remote'u (`ARCHIVE_DOWNLOAD_REMOTE`, boşsa
  `ARCHIVE_B2_REMOTE`) doluyken açıktır. Ham parquet'ler `SEGFC_TMP_DIR` altına iner, iş bitince klasör
  silinir. rclone indirmesi gün başına en fazla 120 sn sürer.
- **DuckDB saat saat toplar:** her saat dosyası ayrı sorgu, sonuçlar Arrow'da birleşir (15 dk bin'ler saat
  sınırını aşmaz). Bellek günün değil tek saatin hacmine bağlıdır. Sınır `SEGFC_DUCKDB_MEMORY_LIMIT`
  (512MB), iş parçacığı `SEGFC_DUCKDB_THREADS` (en çok 2; fazlası 2'ye indirilir), taşma
  `<gün klasörü>/duckdb_spill`'e. 2026-12-20'de tam gün (24 dosya, ~16M satır) tek sorguda
  `OutOfMemoryException: could not allocate block … (488.5 MiB/488.2 MiB used)` veriyordu: medyan tüm
  değerleri bellekte tutar, diske taşamaz. Mac'te gerçekçi boyutlu sentetik gün (12K segment, 3,5M satır):
  64 MB sınırda tek sorgu OOM, saat saat 32 MB'ta bile 1,1 sn. Saat dosyaları bin aralığında çakışırsa
  (exporter dışı bir dosya) warning log'u ve tek sorgu.
- **Önce listeleme:** indirmeden önce günün saat dosyaları `rclone lsf -R --fast-list` ile listelenir (gün
  başına tek Class C). Gün yalnız hâlâ eksik bir lokasyon saati B2'de olup bin deposunda hiç bin'i yoksa
  indirilir: bekleyen saatler ∩ (B2'deki saatler − depodaki saatler) boş değilse. Değilse gün indirilmeden
  10 gün işaretlenir. Bu durumda ya saat depoda zaten vardır ama lokasyonun segmentleri o saat veri
  vermemiştir, ya da saat kaynakta da yoktur (TKM boşluğu). Örnek (Pi, 2026-12-18): depoda 24/24 saat varken
  bekleyen saatler yüzünden gün her gün yeniden indiriliyordu.
- Redis'te `backfill:b2_tried:<YYYY-MM-DD>`:
  - başarıda istatistik JSON'u (10 gün; o gün tekrar çekilmez);
  - indirme gerekmediyse `listed_hours` / `store_hours` / `pending_hours` / `skipped` JSON'u (10 gün);
  - rclone indirme hatasında `error:RcloneError`, listeleme hatasında `error:listing:<Tür>` (6 saat sonra
    yeniden denenir);
  - işleme hatasında `error:<Tür>` (24 saat).
- **Devre kesici:** arka arkaya 2 rclone hatası (listeleme ya da indirme) B2 yolunu 24 saat kapatır, tek
  warning gider (Redis `b2dl:open_until`; `monitor:status` → `b2_access.download_closed_until`). Süre dolunca
  tek deneme yapılır; yine başarısızsa 24 saat daha kapanır. İndirilmiş günü özetleme / depoya yazma hatası
  kesiciyi açmaz: error log + `B2 günü işlenemedi (rclone dışı hata)` warning'i (kapanan kesici geri yükleme
  tatbikatını da atlatıyordu). DuckDB bellek hatası bu warning'de `Hata (bellek)` ve "DuckDB bellek sınırı
  (SEGFC_DUCKDB_MEMORY_LIMIT) aşıldı" diye yazılır; tekrarlarsa "Bellek bütçesi"ne bakın. Elle açmak için:
  `docker exec traffic_redis redis-cli DEL b2dl:open_until b2dl:consecutive_failures`.
- B2 yolunda Python'dan doğrudan HTTPS yok: tek ağ çağrısı indirme remote'una giden rclone; DuckDB'nin eklenti
  otomatik kurma/yükleme ayarları kapalı. `tests/unit/test_archive_uploader.py` bu modüllerde doğrudan HTTP
  istemcisi importunu, http(s)/s3 URL'sini, B2 host'unu ve DuckDB `httpfs`'i yasaklar.
- Bir günün işaretine bakmak: `docker exec traffic_redis redis-cli GET backfill:b2_tried:2026-12-18`.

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

### Eşleme koruması (`sync_location_segments`)

- Her lokasyonun segmentleri `segment_geometry`'de olmalı ve son 24 saatte `segment_traffic_15m`'de
  verisi olmalı.
- **Kapsama kapısı:** `segment_geometry`'de olup son 24 saatte hızı dolu en az bir bin'i olan segment sayısı /
  `segment_geometry` satır sayısı (en çok 1; geometride olmayan canlı segmentler paya girmez, 2026-12-20'de
  bu yüzden 1.053 görünüyordu) `LOCATION_GUARD_MIN_COVERAGE`'ın (0.80; normalde ~0.95) altındaysa TKM kısmi
  sayılır.
  Hiçbir şey yazılmaz, açık alarmlar resolve edilmez, logda `kapsama %NN … kontrol atlandı` warning'i
  çıkar. Sebep: 16 Aralık'ta 2 saat boyunca ~12.9K yerine 24–635 segment geldi; böyle bir kesinti 24
  saati aşarsa eşlemeli segmentlerin çoğu "kayıp" görünür ve o an veri gelen komşulara kalıcı taşınırdı.
- **Toplu sınır:** aynı turda `LOCATION_GUARD_MAX_REMAPS`'ten (3) fazla lokasyon kırıksa hiçbiri yeniden
  eşlenmez; tek `location_mapping:_bulk` critical gider. Sınırın altındaki turlarda bu anahtar resolve
  edilir. Alarm gelirse önce TKM'yi (`tkm_schema`, `data_stale`) ve `segment_geometry` satır sayısını
  kontrol et.
- Kayıp segment için aday: lokasyon noktasına ≤ 200 m, saklı `segment_bearing` ile ±45°, son 24
  saatte verisi olan en yakın segment. Lokasyonun tüm kayıp segmentlerine aday bulunursa eşleme
  güncellenir (`mapping_updated_at`), `segment_bearing` korunur ve tek seferlik warning gider. Geçmiş
  saatler eski segmentle kalır; warning mesajı yeniden hesaplama komutunu (`--dry-run`) yazar.
- Aday yoksa eşleme olduğu gibi kalır, `location_mapping:<KOD>` critical açılır; segment geri
  gelince ya da elle düzeltilince düzelme mesajı gelir. Elle düzeltme:
  `python -m src.scripts.find_nearest_segments` ile adayları listele, sonra
  `UPDATE traffic_locations SET segment_ids = ARRAY[...], mapping_updated_at = now() WHERE code = '<KOD>'`.
- **Yön takası (Kartal, Kumkapı):** Faz 3b'de bu iki lokasyonun gidiş/dönüş seçimi düşük güvenle
  yapıldı. Job son 7 günün 24 sa ufkundaki tahminlerini (hedef saat başına en son tahmin) TKM
  ölçümüyle karşılaştırır. En az 72 eşleşen saat varsa ve **iki yönün de** canlı MAE'si takaslı
  eşlemeyle hesaplanandan kötüyse `location_swap:<GİDİŞ_KODU>` warning açılır. 1 sa ufku
  kullanılmaz: o tahmin lag_1'i, yani eşlenen yönün kendi son ölçümünü izler, takası göstermez.
  Değerler her gün logda: `yön takası kontrolü — ...`.
  - Alarm gelirse: haritada iki segmentin yönünü ve lokasyonun gidiş tanımını kontrol et. Takas
    doğrulanırsa iki satırın `segment_ids`'ini yer değiştir, sonra aşağıdaki yeniden hesaplamayı iki
    kod için koş.

### Eşleme değişince geçmişi yeniden hesaplama (`recompute_location_history`)

Eşleme düzeltilince eski `tkm_segment` saatleri yanlış segmentten hesaplanmış olarak kalır.
`backfill_location_measurements` yalnız eksik saatleri doldurur; bu CLI var olan saatleri de güncel
eşlemeyle yeniden yazar. Kaynaklar sırasıyla `segment_traffic_15m` ve bin deposu. Idempotenttir,
seed/CSV satırlarına dokunmaz. Kaynaklarda karşılığı olmayan eski satırlar silinmez, raporda
`not_recomputed` olarak sayılır.

```bash
# önce dry-run: kaç saat değişecek, örnek bir günün eski → yeni değerleri
docker exec traffic_worker python -m src.scripts.recompute_location_history \
  --codes D100_15TEMMUZ_AVRUPA,D100_15TEMMUZ_AVRUPA_DONUS --dry-run --show-day 2026-12-10
# sonra yaz (aynı komut, --dry-run olmadan); ikinci koşu "changed": 0 göstermeli
docker exec traffic_worker python -m src.scripts.recompute_location_history \
  --codes D100_15TEMMUZ_AVRUPA,D100_15TEMMUZ_AVRUPA_DONUS --show-day 2026-12-10
```
- `--from` verilmezse kaynakların en eski günü, `--to` verilmezse son tam saat kullanılır.
- Gün gün okur. Mac'te 33 günlük depo (2 lokasyon, 1.562 saat) için dry-run 1,7 sn ve en yüksek ~390 MB bellek kullandı.

### Bin deposunun durumu (`store-status`)

Gün başına kaç saatin ve kaç satırın depoda olduğunu gösterir; eksik saatli günler `EKSİK 00–12`
gibi, hiç olmayan günler `YOK` olarak işaretlenir (bugün `(bugün)` ekiyle).
```bash
docker exec traffic_worker python -m src.segment_forecast.cli store-status --incomplete   # yalnız sorunlu günler
docker exec traffic_worker python -m src.segment_forecast.cli store-status --from 2026-12-10 --to 2026-12-18
```
Örnek çıktı (sayılar temsili):
```
gün            saat       satır  durum
2026-12-17    11/24     512.345  EKSİK 00–12
özet: 34 gün (2026-11-14 → 2026-12-17): 33 tam, 1 eksik saatli, 0 yok
```
- Son 20 günden eksik saatli bir gün, 15m'de verisi olduğu sürece bir sonraki 00:40'ta
  (`export_daily_segment_bins`) tamamlanır. Daha eski bir gün için kaynak B2: `segment_forecast.cli
  ingest-b2 --from <gün> --to <gün> --overwrite` (B2'deki tam gün depodakinin yerini alır).
- İlk ve son gün (deponun başladığı gün, bugün) doğal olarak eksik görünür.

### Bin deposunu Pi dışında üretip kopyalama

Bin deposu (`SEGFC_BINS_DIR`, gün başına bir `date=YYYY-MM-DD/bins.parquet`) B2 arşivinden Mac'te
üretilip Pi'ye kopyalanabilir. Pi'nin B2 indirme yolunu ve belleğini kullanmaz. Backfill ve Faz 5
eğitimi depodaki günler için B2'ye gitmez.

1. Mac'te, repo kökünde, salt okunur `b2s3` remote'uyla (`.env`'deki değerleri ezmek için hepsi
   komut satırında):
   ```bash
   ARCHIVE_DOWNLOAD_REMOTE=b2s3:traffic-archive ARCHIVE_RCLONE_BIN=$(which rclone) \
   ARCHIVE_RCLONE_CONFIG=$HOME/.config/rclone/rclone.conf ARCHIVE_RCLONE_EXTRA_ARGS= \
   caffeinate -i python -m src.segment_forecast.cli ingest-b2 --from 2026-11-14 --to 2026-12-16 \
     --store ./segment_bins --threads 2 --memory-limit 1.5GB
   ```
   - Depoda olan günler atlanır (`--overwrite` yoksa).
   - Gün başına rclone indirmesi en fazla 120 sn; B2 günlük indirme kotası dolarsa ("download
     bandwidth or transaction (Class B) cap exceeded") 00:00 UTC'den sonra aynı komutla devam et.
   - 33 gün ≈ 3 dk, ~165 MB depo, en yüksek bellek ~1.2 GB (Mac'te ölçüldü).
   - `segment_bins/` repoya girmez (`.gitignore`).
2. Pi'ye kopyala ve worker'ın volume'üne koy:
   ```bash
   scp -r segment_bins <pi>:/tmp/segment_bins                      # Mac'te
   docker cp /tmp/segment_bins/. traffic_worker:/var/lib/traffic-archive/segment_bins/   # Pi'de
   docker exec traffic_worker sh -c 'ls /var/lib/traffic-archive/segment_bins | wc -l; du -sh /var/lib/traffic-archive/segment_bins'
   rm -rf /tmp/segment_bins
   ```
   - Pi'de aynı gün klasörü varsa üzerine yazılır. B2'den üretilen tam gün, Pi'deki kısmi günün
     yerini alır. Kopyalamadan önce Mac'te `store-status --store ./segment_bins --incomplete` ile kısmi
     gün olmadığını kontrol et; kısmi gün Pi'deki tam günü kısaltır.
   - Worker'ı durdurmaya gerek yok. Yalnız `export_daily_segment_bins`'in koştuğu 00:40 UTC
     civarında kopyalama.
   - Worker root olarak çalıştığı için `docker cp`'nin dosyaları root'a ait yazması sorun değil.

## Arşiv (B2) ve kurtarma

| Job | Zaman (UTC) | Ne yapar |
|---|---|---|
| `archive_segment_traffic` | her saat :10 | Önce vadesi gelmiş en yeni saat, kalan bütçeyle (`ARCHIVE_MAX_CATCHUP_HOURS`) en eskiler: export → B2'ye yükleme → doğrulama (yükleme remote'unun listelemesinden boyut + SHA-1; indirme yok) → `verified`. Başarısız saat 1, 2, 4 … 24 saat arayla yeniden denenir. Yerel kopya silinmez |
| `cleanup_archived_data` | her saat :30 | `ARCHIVE_RETENTION_HOURS`'tan eski `verified` saatleri DB'den siler (`cleaned`): arşivlenmemiş ilk saate kadar `drop_chunks` ile chunk'ları düşürür (disk hemen geri döner; önceki turlardan kalmış boş chunk'lar da gider), sonrasındaki verified saatler satır DELETE. `drop_chunks` başarısızsa satırlar yine silinir, job `False` döner ve `archive_drop_chunks` warning verir. Yerel kopyalar: verified/cleaned saatlerin kopyası `ARCHIVE_LOCAL_KEEP_DAYS` (35) gün sonra; disk %80'i aşarsa en eskiden erken. Bitmemiş saatlerin kopyasına dokunmaz |
| `enforce_retention_backstop` | her saat :40 | 0012'nin koşulsuz 10 günlük native retention'ı yerine: `ARCHIVE_BACKSTOP_DAYS`'ten eski saatleri yalnız verified ya da geçerli yerel kopyalıysa siler; silemediğini `archive_backstop_blocked` ile bildirir. Disk `ARCHIVE_EMERGENCY_DISK_PCT`'yi (%90) aşarsa acil durum: en eski saatler önce yerel parquet'e alınıp silinir |
| `recover_archive` | her saat :50 | DB'de verisi kalmamış bitmemiş saatler: yerel kopya sha256 ile tutuyorsa B2'ye yükler (B2'de aynısı varsa yüklemeden `verified`); yerel kopya yoksa ve B2'de varsa `.sha256` eşiyle doğrular; hiçbiri yoksa `lost` yapar. sha256'sı tutmayan yerel kopya: pyarrow ile okunuyor ve satır sayısı `archive_state` ile aynıysa sha256'sı yenilenip yüklenir; değilse saat klasörü `<ARCHIVE_LOCAL_DIR>/_quarantine/`'e taşınır ve saat yerel kopyası yokmuş gibi ele alınır. Tur başına `ARCHIVE_RECOVERY_HOURS_PER_RUN` (12) saat |
| `backup_schema_metadata` | Pazar 03:00 | Tablo yedeği → `backups/YYYY-MM-DD/`. Aşağıdaki "Tablo yedeği" |
| `restore_drill` | her gün 04:00 | Pazar (ya da önceki tur atlandıysa) bir arşiv saatini indirme remote'undan indirip doğrular. Aşağıdaki "Geri yükleme tatbikatı" |

`archive_state.status`: `pending` → `exported` → `uploaded` → `verified` → `cleaned`; hata `failed`
(`retry_count`, `last_attempt_at`). `lost` terminaldir: DB'de verisi, yerel kopyası ve B2 nesnesi
olmayan saat; arşivleyici, kurtarma ve izleme onu bitmiş sayar.

**Kurtarma, ilk tur:** bir ortamda `recover_archive`'ın ilk turu hiçbir şey değiştirmez, raporu
Telegram'a gönderir: kaç saatin yerel dosyası var, kaçı tutuyor, kaçı yüklenecek, kaçı karantinaya
gidecek, kaçı kayıp. Gerçek kurtarma bir sonraki turda başlar. Raporu elle görmek ya da tek seferde
daha çok saat yüklemek:
```bash
docker exec traffic_worker python -m src.scripts.archive.recover --dry-run
docker exec traffic_worker python -m src.scripts.archive.recover --limit 48
```
`ARCHIVE_RECOVERY_ENABLED=false` yalnız job'u durdurur (worker yeniden başlatılınca); CLI ondan
bağımsız çalışır. Raporu job'dan önce görmek için: job kapalıyken deploy et, `--dry-run` çıktısını
incele, sonra `ARCHIVE_RECOVERY_ENABLED=true` + worker'ı yeniden başlat. CLI dry-run'ı job'un ilk-tur
kaydını (`archive:recovery:dry_run_at`) yazmaz; job açıldığında ilk turu yine yalnız rapor gönderir.

**sha256'sı tutmayan yerel kopyalar:** dosya pyarrow ile baştan sona okunuyor ve satır sayısı
`archive_state.row_count` ile aynıysa yeni sha256/boyut `archive_state`'e yazılır (eskisi `error`
alanında), `.sha256` eşi yenilenir, saat normal yükleme yoluna girer. Okunamıyor ya da satır sayısı
farklıysa saat klasörü `<ARCHIVE_LOCAL_DIR>/_quarantine/segment_traffic/year=…/hour=HH/` altına
taşınır (silinmez; hedef doluysa `hour=HH.1`). Sonra saat yerel kopyası yokmuş gibi ele alınır:
B2'de nesnesi varsa `.sha256` eşiyle doğrulanır, yoksa `lost` olur ve kayıp özetine girer.
`_quarantine/`'i yerel kopya temizliği ve backfill görmez; inceledikten sonra elle silinir.

### Chunk durumu (`segment_traffic`)

`segment_traffic` 1 saatlik chunk'lı hypertable (migration 0013); native retention yok (0018). Disk yalnız
`drop_chunks` ile geri döner: satır DELETE chunk dosyasını küçültmez, geçmiş saatin chunk'ına yeni veri de
gelmez. Normalde chunk sayısı ≈ `ARCHIVE_RETENTION_HOURS` + arşiv gecikmesi (~26), en eski chunk ~1 gün önce.

```bash
docker exec -i traffic_timescaledb sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB"' <<'SQL'
SELECT count(*) AS chunks, min(range_start) AS en_eski_chunk, max(range_end) AS en_yeni_chunk
FROM timescaledb_information.chunks WHERE hypertable_name = 'segment_traffic';
SELECT pg_size_pretty(hypertable_size('segment_traffic')) AS hypertable,
       pg_size_pretty(pg_database_size(current_database())) AS db;
SELECT min(collected_at) AS en_eski_satir, max(collected_at) AS en_yeni_satir FROM segment_traffic;
SQL
docker exec traffic_redis redis-cli GET monitor:status   # segment_traffic_chunks, segment_traffic_oldest_chunk
docker logs traffic_worker --since 2h 2>&1 | grep -E "drop_chunks"
```

En eski chunk en eski satırdan çok eskiyse (örn. 2026-12-21'de chunk'lar 12-07'den, satırlar 12-20'den beri)
boş chunk birikmiş demektir. Sebep `drop_chunks` hatasıdır (`archive_drop_chunks`, worker logu). Düzelince
bir sonraki `cleanup_archived_data` turu (:30) arşivlenmemiş ilk saate kadar bütün chunk'ları tek seferde
düşürür. Arşiv geride kaldığı için düşmeyen chunk'lar arşivlenmemiş veri taşır; onlara elle dokunma.

### B2 indirme yolu (BTK engeli)

B2'nin native indirme host'ları (`f00X.backblazeb2.com`) Türkiye'de BTK tarafından engelli: TCP
bağlantısı açılıyor, TLS kurulmuyor. API ve yükleme host'ları ile S3 uyumlu endpoint
(`s3.eu-central-003.backblazeb2.com`) açık. Bu yüzden:
- Yükleme, doğrulama ve listeleme `ARCHIVE_B2_REMOTE`'ta (native `b2:` remote'u) kalır.
- İçerik indiren her yol (backfill, `ingest-b2`, B2 erişim kontrolü, restore drill)
  `ARCHIVE_DOWNLOAD_REMOTE`'u kullanır: S3 endpoint'li, salt okunur anahtarlı `b2s3` remote'u.
- `b2_access` warning'i gelirse hangi yolun düştüğüne bak. Başka bir alan adı engellenmiş olabilir
  (`curl -v https://<host>` TLS el sıkışmasında takılıyorsa engel).
- **Upload remote'unda tek nesneye dokunan işlem kullanılmaz.**
  - rclone'un b2 backend'i tek nesneyle çalışan işlemlerde nesneyi indirme host'una HEAD/GET ile
    sorar: tek dosya kaynaklı `copy`, `copyto`, `cat`, dosya yoluna `lsjson`/`lsf`. Belirti:
    `failed to HEAD for download: Head "https://f003.backblazeb2.com/file/…": connection reset by peer`.
    Klasör kopyası ve klasör listelemesi API host'unda kalır.
  - Bu yüzden `upload_file` tek dosyayı geçici bir klasörden klasör kopyasıyla yükler, sonra
    listelemeden boyut + SHA-1 ile doğrular. Bu kalıbı kullanan yer `write_daily_manifest`;
    2026-12-18'e kadar her gece bu hatayla düşüyordu, `job_stale:write_daily_manifest` alarmı bu yüzdendi.
  - Tek nesne okuyan yollar (`cat_file`, `copy_file`: B2 erişim kontrolü, kurtarmanın `.sha256`
    okuması, restore drill) yalnız `ARCHIVE_DOWNLOAD_REMOTE` ile çağrılır.
    `tests/unit/test_archive_uploader.py` bu iki kuralı denetler.
  - `ARCHIVE_DOWNLOAD_REMOTE` boşsa bu yollar da native remote'a düşer ve aynı hatayı verir.
  - Hata mesajında `backblazeb2.com/file/` geçen ağ hatası şu ipucunu taşır: "native indirme host'u
    (f00X) BTK engelli; upload remote'unda tek nesneye dokunan işlem kullanılmamalı". Sınıfı ağ kalır.

**Remote'u container'a ekleme / anahtarı yenileme.** rclone ayarı `rclone_config` volume'ünde
(`/root/.config/rclone/rclone.conf`), container yeniden oluşturulunca kaybolmaz.
1. B2 panelinde yalnız `traffic-archive` bucket'ına **Read Only** bir application key oluştur.
2. Pi'de aşağıdaki komutu çalıştır. Anahtar görünmez bir istemle sorulur: ne ekrana ne kabuk
   geçmişine düşer. Komut satırında anahtar yok, yalnız istem var.
   ```bash
   docker exec -it traffic_worker bash -c '
     read -rp "B2 keyID: " KID
     read -rsp "B2 applicationKey (görünmez): " KEY; echo
     rclone config create b2s3 s3 provider=Other region=eu-central-003 \
       endpoint=https://s3.eu-central-003.backblazeb2.com no_check_bucket=true \
       access_key_id="$KID" secret_access_key="$KEY" >/dev/null
     unset KID KEY
     rclone lsd b2s3:traffic-archive/segment_traffic/year=2026'
   ```
   - Remote zaten varsa `config create` üzerine yazar; yenilemede de aynı komut kullanılır.
   - Mac'te aynı komut `docker exec -it traffic_worker` olmadan, `bash -c '…'` ile çalışır.
3. `.env`'de `ARCHIVE_DOWNLOAD_REMOTE=b2s3:traffic-archive` olmalı. Değiştiyse worker'ı yeniden başlat.
4. `SECRET_EXPIRY_B2_DOWNLOAD_KEY=YYYY-MM-DD` ile anahtarın süresini izlet (B2 key'e süre verildiyse).
5. Doğrulama: `docker exec traffic_redis redis-cli DEL monitor:b2_access`. Bir
   sonraki monitor turu (5 dk) erişim kontrolünü hemen yeniden koşar; `b2_access` alarmı varsa düzelir.

**Yükleme anahtarını yenileme** (`ARCHIVE_B2_REMOTE`, native `b2:` remote'u; `b2_access` "yükleme/listeleme"
yolunda yetki hatası verirse). B2 panelinde `traffic-archive` bucket'ına **Read and Write** yeni bir
application key oluştur, sonra yalnız kimlik bilgilerini güncelle (remote'un diğer ayarları kalır):
```bash
docker exec -it traffic_worker bash -c '
  read -rp "B2 keyID: " KID
  read -rsp "B2 applicationKey (görünmez): " KEY; echo
  rclone config update b2 account="$KID" key="$KEY" >/dev/null
  unset KID KEY
  rclone lsd b2:traffic-archive'
docker exec traffic_redis redis-cli DEL monitor:b2_access
```
Eski anahtarı B2 panelinde ancak yeni anahtar çalıştıktan sonra sil. Süre verildiyse
`SECRET_EXPIRY_B2_UPLOAD_KEY=YYYY-MM-DD`.

### B2 hata sınıfları (kota / yetki / ağ)

Tüm rclone hataları tek yerde sınıflanır (`src/infrastructure/rclone.py` `classify_rclone_error`):

| Sınıf | Kalıp | Ne olur |
|---|---|---|
| kota | "cap exceeded", `download_cap_exceeded`, `transaction_cap_exceeded`; S3 yolunda **gövdesiz 403** (`api error Forbidden: Forbidden`) + aynı remote'ta listeleme çalışıyor | İndirme yolu bir sonraki 00:00 UTC'ye kadar kapanır + "B2 günlük kotası doldu (00:00 UTC'de sıfırlanır; Caps & Alerts)" (warning). Arşiv/kurtarma turu durur, kalan saatler sonraki tura; kota hatası `retry_count`'u artırmaz (`archive_state.error` bu metinle başlar). İki sıfırlamadan sonra da sürüyorsa critical. Silme yine yalnız verified ya da yerel kopyalı saatlerde (backstop), veri kaybolmaz |
| yetki | 401, `bad_auth_token`, `expired_auth_token`, `unauthorized`, `InvalidAccessKeyId`, `SignatureDoesNotMatch`; gövdesiz 403 + listeleme de reddediliyor | critical "B2 anahtarı reddedildi"; indirme yolu 24 sa kapalı, arşiv turu durur. Anahtarı yenile (yukarıda) |
| ağ | i/o timeout, deadline exceeded, connection reset, TLS …; Python tarafında `TimeoutError` (ssl el sıkışma zaman aşımı dahil), `ConnectionError`, httpx / requests / urllib3 zaman aşımları (rclone hatası işlenirken gelen zaman aşımı dahil) | Arka arkaya 2 rclone hatası → yol 24 sa kapalı; "B2'de yeni bir alan adı engellenmiş olabilir". Hata metninde native host (`f00X.backblazeb2.com`) varsa mesaja BTK ipucu eklenir |
| nesne yok | rclone exit 3/4, `NoSuchKey` | İndirme yolunun hatası sayılmaz. Tatbikatta: arşivde `verified` görünen saatin nesnesi yok → critical |

Çıplak 403 ya da metinli `AccessDenied` tek başına yetki sayılmaz; karar aynı turdaki listelemeyle
verilir. Kotanın kendisi: B2 panelinde **Caps & Alerts** (günlük indirme bant genişliği, Class B/C
işlem sınırı). Elle kontrol: `docker exec traffic_redis redis-cli GET monitor:status` →
`b2_access.upload_kind` / `download_kind` / `download_closed_reason`.

### Geri yükleme tatbikatı (`restore_drill`)

Her gün 04:00 UTC çalışır ama yalnız **Pazar** (ya da önceki tur atlandıysa ertesi gün) bir saat dener:
- Aday: `archive_state`'te `verified` ya da `cleaned` (kurtarmayla yüklenenler dahil) ve sha256'sı olan
  saatlerden rastgele biri; 10 günden eski `cleaned` saatler 4 kat ağırlıklı (DB'de kopyası kalmamış
  saat asıl risk).
- `ARCHIVE_DOWNLOAD_REMOTE`'tan (boşsa `ARCHIVE_B2_REMOTE`) tek dosya, en fazla 120 sn, `SEGFC_TMP_DIR`
  altında geçici dizine indirilir; iş bitince silinir. Bir saat birkaç MB: kotayı zorlamaz.
- Kontrol: sha256 = `archive_state.sha256`; pyarrow baştan sona okuyor; satır sayısı
  `archive_state.row_count` (boşsa B2'deki `manifest.json`) ile aynı; exporter'ın 7 kolonu var.
- Uyuşmazlık → tek critical "Geri yükleme tatbikatı başarısız" (sorunlar + yeniden deneme komutu).
- İndirme yolu kapalıysa (devre kesici: kota / yetki / ağ) ya da indirme ağ/kota hatası verirse
  "atlandı" (info log), ertesi gün yeniden; 3 gün üst üste → `restore_drill_skipped` warning.
- Son başarılı tatbikat Redis'te `archive:restore_drill:last_ok`; son sonuç `…:last_result`.
  `monitor_system` 8 günden eskiyse `restore_drill_stale` warning verir; `redis-cli GET monitor:status`
  → `restore_drill_last_ok`.

Elle (devre kesiciye bakmaz; sonucu Redis'e yazar ama alarm üretmez):
```bash
docker exec traffic_worker python -m src.scripts.archive.restore_drill --dry-run   # seçimi göster
docker exec traffic_worker python -m src.scripts.archive.restore_drill             # rastgele bir saat
docker exec traffic_worker python -m src.scripts.archive.restore_drill --hour 2026-12-10T11:00  # UTC
```
Çıkış kodu: 0 başarılı (dry-run dahil), 1 uyuşmazlık, 2 atlandı / saat verified-cleaned değil.

### Tablo yedeği (`backup_schema_metadata`)

Her Pazar 03:00 UTC, yükleme remote'una (`ARCHIVE_B2_REMOTE`):
```
backups/YYYY-MM-DD/schema.sql (+ .sha256)          pg_dump --schema-only (başvuru; şema migration'lardan kurulur)
backups/YYYY-MM-DD/traffic_locations.parquet        eşlemeler (segment_ids, segment_bearing, mapping_updated_at)
backups/YYYY-MM-DD/tunnel_segments.parquet
backups/YYYY-MM-DD/model_registry.parquet           metrics (JSONB) metin olarak
backups/YYYY-MM-DD/calendar_overrides.parquet
backups/YYYY-MM-DD/weather_data.parquet
backups/YYYY-MM-DD/traffic_measurements.parquet     yalnız source='tkm_segment'
backups/YYYY-MM-DD/archive_state.parquet            B2 arşivinin dizini (saat başına durum, sha256, satır sayısı)
backups/YYYY-MM-DD/<dosya>.sha256, manifest.json    satır sayıları, sha256, boyut, alembic sürümü
```
Yükleme tek `rclone copy`, doğrulama tek listeleme (her dosyada boyut + B2 SHA-1; arşivle aynı yol).
Herhangi bir adım başarısızsa job False döner (`job_stale:backup_schema_metadata`), diğer adımlar yine
denenir. Eski yedekler (`metadata/…`, `schema/…` ve eski `backups/` günleri) koddan silinmez; bucket
yaşam döngüsü ayarına kod dokunmaz.

**Tahmini boyut** (zstd parquet; dev DB'de ölçülen bayt/satır):

| Dosya | Ölçüm (dev) | Prod tahmini |
|---|---|---|
| traffic_measurements (tkm_segment) | 9.345 satır → 35 KB (~3,8 B/satır) | 12 lokasyon × 24 sa ≈ 105 bin satır/yıl → ~0,4 MB/yıl |
| weather_data | 576 satır → 7,4 KB | lokasyon × saat × (tahmin/gerçek) ≈ en çok 210 bin satır/yıl → ~2 MB/yıl |
| traffic_locations, tunnel_segments, calendar_overrides | 4 KB, 1 KB, 1 KB | aynı mertebe |
| model_registry | 1 satır → 3 KB | onlarca satır → < 50 KB |
| schema.sql | – | ~50–100 KB |

Haftalık yedek ilk yıl birkaç MB'ı geçmez; 52 yedek/yıl ≈ en çok ~150 MB B2. Gerçek boyutlar her
yedeğin `manifest.json`'unda ve job logunda (`backup_schema_metadata: {... "bytes": …}`).

**Geri yükleme (yeni disk / yeni Pi; sıra önemli):**
1. Boş DB: `docker compose up -d timescaledb redis`, sonra şema migration'lardan:
   `docker compose run --rm migrate` (ya da `python -m src.scripts.migrate`). init.sql ve migration'lar
   12 lokasyonu ve eşlemelerini yazar. **worker'ı ve api'yi henüz başlatma** (job'lar boş tablolara yazmasın).
2. Hangi yedek: `docker compose run --rm worker rclone lsf b2s3:traffic-archive/backups/`
   (indirme remote'u; Class C listeleme).
3. Kontrol (indirir, sha256 eşlerini ve satır sayılarını doğrular, DB'ye yazmaz):
   ```bash
   docker compose run --rm worker python -m src.scripts.archive.metadata_backup restore --date YYYY-MM-DD --dry-run
   ```
   Çıktıda "yedek … (alembic X), DB alembic Y": yedeğin alembic'i DB'den yeniyse önce yeni kodu deploy
   edip migrate et (yedekte DB'de olmayan kolon varsa restore reddeder). Lokasyon id'leri yedektekiyle
   çelişirse (`traffic_locations KOD: yedekte id …`) hiçbir tablo yazılmaz.
4. Geri yükle (var olan satırlara dokunmaz, `ON CONFLICT DO NOTHING`; `traffic_locations`'ta yalnız
   yedekteki eşleme daha yeniyse eşleme kolonları güncellenir; seri id'ler `setval` ile ileri alınır):
   ```bash
   docker compose run --rm worker python -m src.scripts.archive.metadata_backup restore --date YYYY-MM-DD
   # tek tablo: --tables calendar_overrides,model_registry   önceden indirilmiş klasör: --src /yol
   ```
5. `docker compose up -d` (worker + api). Ham `segment_traffic` B2'de kalır; yedek tarihinden sonraki
   saatlik ölçümler için bin deposu `ingest-b2` ile (B2 indirme kotasına dikkat, "B2 hata sınıfları"),
   sonra `python -m src.scripts.backfill_location_measurements` (yukarıdaki "Canlı lokasyon verisi").
6. `archive_state` geri yüklenir (yalnız eksik saatler eklenir, var olan satıra dokunulmaz): geri yükleme
   tatbikatı eski saatleri yeniden aday görür. Yedekte bitmemiş (`pending`/`failed`) görünen ve DB'de verisi
   olmayan saatleri `recover_archive` ele alır: B2'de varsa `.sha256` ile doğrular, yoksa ve yerel kopya da
   yoksa `lost` yapar (ilk turu yine yalnız rapor).
7. Model dosyaları bu yedekte değil (`model_registry` yalnız kayıt, metrikler ve `artifact_path`). 1.0.0
   (2025 dedektör) dosyaları imajla gelir; yeniden eğitilmiş sürümler B2'den: aşağıdaki "Lokasyon
   modelleri → Model dosyalarını geri yükleme".

## Lokasyon modelleri (yeniden eğitim, canlı doğruluk, rollback, geri yükleme)

| Job | Zaman (UTC) | Ne yapar |
|---|---|---|
| `retrain_location_models` | Pazar 02:00 (zaman aşımı 1 sa) | Şampiyon / challenger / mevsimsel profil arasından en iyi tahminci; spawn edilen alt süreçte (aşağıda "Bellek"); özet Telegram'a. `RETRAIN_ENABLED=false` ile durur |
| `compute_forecast_metrics` | her gün 05:15 | Son 7 yerel günün 1/6/24 sa tahminlerini gerçekleşen `tkm_segment` ölçümüyle karşılaştırır → `location_forecast_metrics`; `forecast_mae:<KOD>` alarmı |

**Dosyalar ve registry.** Prod'da modeller kalıcı volume'de: `MODELS_DIR=/var/lib/traffic-archive/models`
(worker yazar, api salt okunur bağlar; compose sabitler). Düzen
`<MODELS_DIR>/lightgbm/lightgbm_<KOD>_<sürüm>.lgbm.joblib` + `_features.joblib` + iki `.sha256` eşi.
Mevsimsel profil sürümü (Faz 5b) aynı klasörde, aynı ailede: `lightgbm_<KOD>_<sürüm>.profile.joblib`
(yerel saat × haftanın günü ortalama tablosu + eğitim aralığı) + `_features.joblib`; registry'de
`metrics.kind = "profile"` (model sürümlerinde `"lightgbm"`, Faz 5 sürümlerinde alan yok = model).
Profil tahmini lag'leri ve havayı yok sayar; resmi tatil ve arife günleri Pazar sayılır.
Sürüm adı eğitim anının UTC saati: `YYYY.MM.DD.HHMM`. İmajdaki `models_saved/` 2025 dedektör modellerini
(1.0.0) taşır ve hiç silinmez. Aktif sürüm `model_registry.is_active` (lokasyon başına tek aktif satır;
`uq_model_registry_one_active`). Worker ve api her tahminde aktif sürümü okur; dosya değiştiyse modeli
yeniden yükler (logda `[KOD] model sürümü değişti: … → …`), restart gerekmez. Registry'de aktif satır
yoksa ilk kökteki en yeni dosya kullanılır (boş volume → imajdaki 1.0.0). Registry'deki sürümün dosyası
yoksa en yeni dosyaya düşülür ve error loglanır.

**Haftalık tur (`src/services/retrain.py`):**
1. Derin geçmiş: `RETRAIN_HISTORY_START`'tan (2026-04-26) bugüne eksik saatler `backfill_missing` ile,
   sırasıyla `segment_traffic_15m` → bin deposu (sınırsız) → yerel arşiv (2 gün) → B2 (tur başına
   `RETRAIN_B2_DAYS_PER_RUN`, varsayılan 2 gün; `0` B2'yi kapatır). Saatlik backfill'le aynı
   `backfill:b2_tried:<gün>` işareti; saatlik job'un 10 günlük penceresi dışındaki gün 120 gün yeniden
   denenmez. Bu derin günlerde indirmeden önce günün saat dosyaları `rclone lsf -R --fast-list` ile
   listelenir (gün başına tek Class C çağrısı, tur başına en çok 120 gün): 20'den az
   `hour=HH/segment_traffic_*.parquet` varsa gün indirilmez, bütçeden düşmez, işareti 120 gün kalır ve
   özette "B2'de eksik gün" olarak yazılır (2026-08-11 → 2026-11-13 kayıp penceresi böyle atlanır,
   bütçe Nisan–Temmuz'a kalır). 20+ saatli günde de saatlik backfill'deki kural geçerlidir: yalnız bekleyen
   saatlerden biri B2'de olup depoda yoksa indirilir. Listeleme hatasında gün o turda indirilmez (6 saat
   sonra yeniden). Nisan–Temmuz geçmişi için bin deposunu Pi dışında üretip kopyalamak (yukarıda "Bin
   deposunu Pi dışında üretip kopyalama") B2 kotasını yemez; ilk turda bin deposundan yazılır.
2. Registry'de satırı olmayan lokasyonun imajdaki 1.0.0 modeli şampiyon olarak kaydedilir
   (`metrics.source = detector-2025`, `trained_at` = 2025 verisinin sonu); aktif satır yoksa aktif olur.
3. Yön kapısı: son 28 günün `tkm_segment` ölçümlerinin hafta içi profili, 2025 dedektör profiline
   (`src/services/reference/detector_profiles_2025.json`) karşı düz ve takaslı karşılaştırılır
   (`check_mapping_direction` ile aynı ölçüt). Takas şüphesi olan çiftte yeni aday (profil dahil) terfi etmez.
4. Lokasyon başına: en az 20 saati ölçülmüş yerel gün sayısı < `RETRAIN_MIN_HISTORY_DAYS` (28) →
   "atlandı (geçmiş X/28 gün)". **Tam gün kuralı:** 20'den az ölçülü saati olan yerel günler (kurtarılmış
   3 saatlik günler dahil) eğitim örneklerinden, lag/rolling girdisinden, `fit_state`'ten ve profilden
   tamamen çıkarılır; ölçüm tablosunda kalırlar, backtest geçmişi ve hedefleri (canlı gibi) onları kullanır.
   Backtest penceresi son `RETRAIN_BACKTEST_DAYS` (14) gün; canlıdaki gibi özyinelemeli 1 sa ve 24 sa MAE
   (başlangıç saati c, son gerçek ölçüm c-1, hava arşivden; aşağıda "Hava"). Adaylar:
   - **şampiyon**: registry'deki aktif sürüm (model ya da profil);
   - **challenger**: **(a)** backtest öncesi son `RETRAIN_RECENT_DAYS` (90) gün, **(b)**
     `RETRAIN_HISTORY_START`'tan beri tüm geçmiş (yalnız (a)'dan fazla örnek getiriyorsa); skoru düşük olan;
   - **profil**: (a) dilimindeki ölçülen saatlerin yerel saat × gün ortalaması (tatil/arife → Pazar). Canlıda
     sunulacak aynı sınıf (`ProfileTrafficModel`) aynı özyinelemeden geçer: ölçülen = sunulan.

   Eğitim örneği kuralı: hedef saat ölçülmüş, altı lag'in hepsi var, iki rolling penceresinde saatlerin
   ≥ %75'i ölçülmüş. İnterpolasyon yok; rolling'deki eksik saat canlıdaki gibi mevsimsel ortalamayla girer.

   **Sızıntısız değerlendirme:** TKM ile eğitilmiş şampiyon (`metrics.train_to`, eğitim verisinin hariç
   sonu) pencerenin bir kısmını eğitimde görmüştür. Karar yalnız `train_to`'dan sonraki başlangıç
   saatlerinde verilir; challenger ve profil de aynı saat alt kümesinde skorlanır. Alt küme
   `RETRAIN_MIN_DECISION_DAYS` (varsayılan 6) günden kısaysa o hafta karar yok ("şampiyon sızıntısız
   değerlendirilemedi (… 5.9 gün < 6)"), şampiyon kalır. detector-2025 şampiyonu TKM görmediği için tüm
   pencere. Rapor ve özet tam pencere skorlarını da gösterir. Haftalık turda bir önceki turun terfisi tam
   7.0 gün alır; eşik 7 değil 6, çünkü son ölçülen saat bir saat erken kalınca 6.96 gün olur ve 7'lik eşik o
   lokasyonun kararını bir hafta öteler. Hafta içinde elle koşulan bir turun terfisi de ertesi Pazar 6 günü
   doldurmayabilir, o lokasyon bir hafta bekler.
5. **Karar (en iyi tahminci):** skor = 1 sa ve 24 sa MAE ortalaması.
   - **Yeni aday:** challenger ile profilden skoru ölçülebilen düşük olanı. Challenger profilden en az
     `RETRAIN_MIN_IMPROVEMENT` (%2) iyi değilse profil seçilir: aynı isabette daha basit, kendi tahminini
     geri beslemeyen model.
   - **Şampiyonla karşılaştırma:** yeni aday şampiyondan en az %2 iyiyse terfi eder, değilse şampiyon kalır
     (model ↔ profil her hafta gidip gelmesin). Şampiyon ölçülemiyorsa yeni aday alınır.
   - Örnek (Pi, 2026-12-18, CAGLAYAN_DONUS): profil 8.60, challenger 8.72, şampiyon 11.33. Yeni aday
     profil olur ve şampiyondan %24 iyi olduğu için terfi eder. (İlk 5b kuralı kazananın profil dahil her
     adaydan %2 iyi olmasını istiyordu; profil challenger'dan yalnız %1.4 iyi olduğu için 11.33'lük
     şampiyon kalıyordu.)
   - Yön kapısı şüphesinde ya da sızıntısız aralık `RETRAIN_MIN_DECISION_DAYS`'ten kısayken terfi yok.
   - Terfi eden challenger varyantı ya da profil backtest penceresi dahil yeniden eğitilir (profil: (a)
     diliminin başından sona), `MODELS_DIR`'e yazılır, registry'de aktif olur. `prediction_service`
     değişmeden ikisini de 1–24 sa'te sunar.
6. Sürüm sınırı: lokasyon başına en yeni `RETRAIN_KEEP_VERSIONS` (3) TKM sürümü + aktif sürüm kalır;
   eskilerin registry satırı ve volume'deki dosyaları silinir (B2 yedeği kalır). detector-2025 satırı
   sayılmaz, silinmez.
7. B2 yedeği: terfi eden sürümün 4 dosyası (model ya da `.profile.joblib` + özellik durumu + eşleri)
   `<ARCHIVE_B2_REMOTE>/models/<KOD>/<sürüm>/`'e klasör kopyasıyla yüklenir, listelemeden boyut + B2
   SHA-1 ile doğrulanır (tek nesneye dokunulmaz, BTK). Doğrulanınca `model_registry.backup_verified_at`
   doğrulamanın gerçek anıyla dolar (turun başlangıcı değil). Başarısızsa terfi yine olur, warning gider
   ve her tur `backup_verified_at` boş TKM sürümleri yeniden denenir. `ARCHIVE_ENABLED=false` iken atlanır.

**Hava.** Open-Meteo arşivi (`archive-api.open-meteo.com`) 3 kez denenir, aralarda 15 ve 45 sn beklenir.
Yine olmazsa önbellekteki en yakın CSV kullanılır: `SEGFC_TMP_DIR/weather_cache`, önce aynı koordinat,
yoksa en yakın; eşitlikte en geç biten aralık. CSV'nin boşlukları `weather_data` ile doldurulur
(`collect_weather`'ın son tahmini; yağış `precipitation`, kar `snowfall`). Kalan saatler eskisi gibi 0 kabul
edilir ve `weather_missing_hours`'a sayılır. Lokasyon hata sayılmaz: özet satırına "hava eksik: Open-Meteo
arşivi yanıt vermedi (…); önbellek … + weather_data N saat; M saat yine eksik (0 kabul)", başlığa "hava eksik
N" yazılır. Bir lokasyonda 3 deneme tükenince aynı turdaki sonraki lokasyonlar tek deneme yapar; böylece arşiv
kapalıyken 12 lokasyon × 3 deneme 1 saatlik job süresini yemez. Bir başarı bunu sıfırlar.

**Bellek.** Tur worker sürecinin içinde değil, spawn edilen bir alt süreçte çalışır
(`model_worker.run_in_child`). Özetteki "tepe bellek" alt sürecin kendi `ru_maxrss`'idir. Eskiden worker'ın
ömür boyu tepesiydi: 2026-12-20'de 1419 MB raporlanmıştı, worker sınırı o zaman 1536 MB'tı (şimdi 2560 MB,
"Bellek bütçesi"). İş bitince alt süreç kapanır ve belleği işletim sistemine döner. Alt sürecin kendi import
tabanı birkaç yüz MB'tır (macOS'ta ~257 MB ölçüldü). Konteyner sınırı worker + alt süreç toplamına uygulanır.
Alt süreç açılışta `oom_score_adj` değerini 1000'e çeker: sınır aşılırsa çekirdek boyuttan bağımsız önce onu
seçer. Worker ayakta kalır, `Model yeniden eğitimi alt süreci sonuçsuz bitti` warning'i gider.
Job zaman aşımında (1 sa) alt süreç sonlandırılır. Elle koşulan `retrain_models` CLI'ı zaten ayrı süreçtir.
Bellek değeri: `docker exec traffic_redis redis-cli GET retrain:last_report` → `peak_rss_mb`.

Özet Telegram'da: lokasyon başına karar ve canlıya giren tür (`terfi → profil` / `terfi → model(a)`),
karar alt kümesindeki challenger / şampiyon (`şampiyon[profil]`) / profil 1–24 sa MAE'leri, alt küme
kısıtlıysa "karar N gün (… sonrası)" ve tam pencere skorları, B2 yedeği durumu, derin geçmiş satırı
(doldurulan saat, B2'den indirilen günler, "B2'de eksik gün"), süre, tepe bellek. Tam rapor Redis
`retrain:last_report` (60 gün). Tur başarısızsa (genel hata ya da tüm lokasyonlar hata)
warning, 2 tur üst üste `retrain_failed` critical (`retrain:fail_streak`).

**Elle koşma** (worker container'ında; önce dry-run: DB'ye, model dizinine ve B2'ye yazmaz (yalnız hava önbelleği, SEGFC_TMP_DIR), karar ve MAE'leri raporlar):
```bash
docker compose -f docker-compose.prod.yml exec worker python -m src.scripts.retrain_models --dry-run --no-backfill --report /var/lib/traffic-archive/tmp/retrain_dry.json
docker compose -f docker-compose.prod.yml exec worker python -m src.scripts.retrain_models --notify   # gerçek tur
# tek lokasyon: --codes KUMKAPI,KUMKAPI_DONUS     tek lokasyonu elle eğitip pasif kaydetmek: python -m src.scripts.train_model --location KUMKAPI
```

**Rollback** (registry'de aktif sürümü değiştirir; bir sonraki tahmin turunda, her saat :07, kullanılır).
`--list` her sürümün türünü (`lightgbm` / `profile`) gösterir; profil sürümüne dönmek ya da profilden modele
dönmek aynı komuttur:
```bash
docker compose -f docker-compose.prod.yml exec worker python -m src.scripts.rollback_model --location KUMKAPI --list
docker compose -f docker-compose.prod.yml exec worker python -m src.scripts.rollback_model --location KUMKAPI          # aktiften bir önceki
docker compose -f docker-compose.prod.yml exec worker python -m src.scripts.rollback_model --location KUMKAPI --to 1.0.0
```
Dosyası olmayan sürüme dönülmez ("dosyası MODELS_DIR'de ve imajda yok"): önce aşağıdaki gibi B2'den geri
yükle. Rollback'ten sonraki Pazar turu, bir aday (challenger ya da profil) yine kuralları geçerse yeni bir
sürümü terfi ettirebilir; kalıcı durdurmak için `RETRAIN_ENABLED=false`.

**Model dosyalarını geri yükleme** (yeni disk / volume kaybı; önce "Tablo yedeği" ile `model_registry`):
```bash
# 1) registry: hangi sürümler vardı, hangisi aktifti (yalnız eksik satırlar eklenir)
docker compose -f docker-compose.prod.yml run --rm worker python -m src.scripts.archive.metadata_backup restore --date YYYY-MM-DD --tables model_registry
docker compose -f docker-compose.prod.yml run --rm worker python -m src.scripts.rollback_model --location KUMKAPI --list   # "dosya YOK" olanlar
# 2) aktif sürümün dosyaları, indirme remote'undan klasör kopyasıyla volume'e
docker compose -f docker-compose.prod.yml run --rm worker rclone copy b2s3:traffic-archive/models/KUMKAPI/2026.12.20.0200 /var/lib/traffic-archive/models/lightgbm/
# 3) sha256 doğrula (her dosya için "OK")
docker compose -f docker-compose.prod.yml run --rm worker sh -c 'cd /var/lib/traffic-archive/models/lightgbm && sha256sum -c lightgbm_KUMKAPI_2026.12.20.0200*.sha256'
```
B2'de hangi sürümler var: `rclone lsf -R b2s3:traffic-archive/models/`. Dosyası geri gelmeyen aktif
sürüm için `rollback_model --to 1.0.0` (imajdaki model) yeter; restart gerekmez.

**Canlı doğruluk.** `location_forecast_metrics(date, location_id, horizon_hours, model_version, model_name, n,
mae_kmh)`; `model_name` tahmini üreten tür (`lightgbm` / `profile`, migration 0021; eski satırlarda boş):
gün = hedef saatin yerel günü; her (lokasyon, hedef saat, ufuk) için en son üretilmiş, degraded olmayan
(güven > 0.3) tahmin. Job son 7 günü her gün yeniden yazar (geç gelen backfill ölçümleri de girer).
Günlük özet dünkü 1/6/24 sa MAE'lerini (satır sonunda tür) ve son Kartal/Kumkapı yön takası kontrolünü (canlı 24 sa MAE g/d,
takaslı MAE, dedektör profili Δr ve kararın dayanağı) yazar.
```sql
SELECT f.date, l.code, f.horizon_hours, f.model_version, f.model_name, f.n, round(f.mae_kmh::numeric, 2)
FROM location_forecast_metrics f JOIN traffic_locations l ON l.id = f.location_id
WHERE f.date > current_date - 14 ORDER BY 1 DESC, 2, 3;
```

## Segment tahmini (tüm segmentler, 15 dk – 24 sa)

Kod: `src/segment_forecast/` (model), `src/services/segment_forecast_worker.py` (job'lar),
`src/api/v1/routes/segment_forecast.py` (API, yalnız Redis ve `segment_forecast_metrics` okur).

| Job | Zaman (UTC) | Ne yapar |
|---|---|---|
| `aggregate_segment_bins` | :01 :16 :31 :46 | `segment_traffic` → `segment_traffic_15m` (Faz 3a) |
| `generate_segment_forecasts` | :03 :18 :33 :48 | Son 7 günlük panel (geçmiş günler bin deposundan, bugün ve depoda olmayan saatler 15m'den) → her segment × 8 ufuk → Redis. Panel bellekte tutulur: her tur yalnız son 2 saat 15m'den yenilenir, 6 saatte bir ya da segment listesi değişince tam yüklenir. Önceki tur sürüyorsa atlar |
| `evaluate_segment_forecasts` | her saat :52 | Önceki saatin hedef bin'lerini her ufkun tahminiyle karşılaştırır → `segment_forecast_metrics` (saat × ufuk tek satır) |
| `export_daily_segment_bins` | 00:40 | Son 20 günün depoda olmayan saatleri 15m'den bin deposuna |
| `refresh_segment_profile` | Pazartesi 02:40 | Haftalık profili son 56 günle yeniler (model yeniden eğitilmez; < 20 saatli günler hariç) |
| `segment_forecast_startup` | açılıştan 2 dk sonra | Modeli yükler, ilk cron'u beklemeden bir tahmin üretir |
| `backup_segment_artifact` | kuyruktan | Etkin sürümün doğrulanmış B2 yedeği yoksa (tahmin turu tetikler, 6 saatte en çok bir kez) |

Artefakt yoksa job'lar sessizce atlar, monitor `segfc_model` warning'i verir. Model ilk kez Mac'te eğitilip
Pi'ye kopyalanır. Sonrası aylık trainer'da (aşağıda "Aylık trainer").

**Sunum kuralı.** Eğitimin backtest'inde her ufuk için model, persistence ve profil MAE'si ölçülür. Model, en iyi
baseline'dan en az %2 iyi değilse o ufukta baseline sunulur. Seçim artefaktın `meta.json` → `serving`
alanında, canlıda `/segments/forecast/meta` → `serving` / `served` ve her ufuk yanıtında `served`. Profil, resmi tatil
ve dini bayram arifelerinde Pazar sayılır (28 Ekim hariç; lokasyon modelleriyle aynı takvim).

**API** (`/api/v1/segments/forecast`):
- `?horizon=60` → o ufkun tüm segmentleri `[[segment_id, hız km/s, sınıf], ...]` (ham JSON, ~200 KB, gzip ~63 KB).
  Desteklenmeyen ufukta 422, tahmin yoksa 404.
- `/meta`: sürüm, `issued_at`, `origin_bin_start`, ufuk başına sunulan tahminci, üretilebilen sınıflar
  (`classes`), backtest MAE / sınıf metrikleri, son bin kapsaması, panel / tahmin süreleri.
- `/segment/{id}`: tek segmentin 8 ufku (hedef bin başlangıcıyla).
- `/metrics?hours=24`: son N saatin canlı doğruluğu (ufuk başına n-ağırlıklı MAE, sınıf doğruluğu, makro-F1,
  persistence MAE, yoğun dilim MAE'si) ve `backtest`. `jam_min_class` yoğun kümesinin alt sınırını yazar (4).

**Redis anahtarları** (hepsi TTL'li):

| Anahtar | TTL | Boyut (14.246 segment) |
|---|---|---|
| `segfc:h:{dk}` (8 ufuk) | 1 sa (`SEGFC_LATEST_TTL_SECONDS`) | 0,22 MB her biri |
| `segfc:seg` (hash, geçici anahtara yazılıp RENAME) | 1 sa | 2,1 MB |
| `segfc:meta` | 1 sa | 5 KB |
| `segfc:run:{origin}` (online değerlendirme, zlib + float16) | 26 sa (`SEGFC_RUN_TTL_SECONDS`) | 0,31 MB × 104 |
| `segfc:backup_attempt:{sürüm}` | 6 sa | — |

Kalıcı durumda toplam ~36 MB (`MEMORY USAGE` ile ölçüldü). Her tur ~4,3 MB yazar; AOF açık olduğu için Redis
diske günde ~0,4 GB ekler, AOF dosya boyutu ikiye katlandıkça yeniden yazılır.

**Artefaktı Pi'ye koyma ve etkinleştirme** (sürüm klasörü: `model_h*.txt`, `profile.npz`, `graph.npz`,
`segments.parquet`, `meta.json`, `report.md`, `manifest.json`):
```bash
scp -r segfc_models/<sürüm> <pi>:/tmp/                                                   # Mac'te
docker exec traffic_worker mkdir -p /var/lib/traffic-archive/segment_forecast/models      # Pi'de
docker cp /tmp/<sürüm> traffic_worker:/var/lib/traffic-archive/segment_forecast/models/
docker exec traffic_worker python -m src.segment_forecast.cli verify-artifact --version <sürüm>
docker exec traffic_worker python -m src.segment_forecast.cli activate --version <sürüm>
rm -rf /tmp/<sürüm>
```
- `verify-artifact` her dosyanın boyutunu ve sha256'sını `manifest.json`'la karşılaştırır.
- `activate` doğrulama geçerse `LATEST`'i atomik olarak değiştirir; tutmazsa `LATEST`'e dokunmaz ve exit 1 döner.
- Worker yeni sürümü bir sonraki turda restart'sız yükler; önceki sürüme dönmek için aynı komut eski sürüm adıyla.
- Doğrulama: `docker logs traffic_worker 2>&1 | grep -E "Segment tahmin modeli yüklendi|generate_segment_forecasts"`
  → `toplam X s, RSS Y MB`; `docker exec traffic_redis redis-cli TTL segfc:meta` (≤ 3600);
  `curl -s https://traffic.oguzhangokcekoca.com/api/v1/segments/forecast/meta`.

**B2 yedeği.**
- Worker etkin sürümü yükleme remote'una (`ARCHIVE_B2_REMOTE`) `models/segment/<sürüm>/` olarak klasör kopyasıyla
  yükler.
- Önce yerel manifest (boyut + sha256), yüklemeden sonra listelemeden boyut + B2 SHA-1 doğrulanır.
- Doğrulanınca sürüm klasörüne `b2_backup.json` yazılır, bir daha yüklenmez.
- Hata → `segfc_backup` warning, 6 saat sonra yeniden denenir.

Geri yükleme (yeni disk):
```bash
docker compose -f docker-compose.prod.yml run --rm worker rclone copy b2s3:traffic-archive/models/segment/<sürüm> /var/lib/traffic-archive/segment_forecast/models/<sürüm>
docker compose -f docker-compose.prod.yml run --rm worker python -m src.segment_forecast.cli activate --version <sürüm>
```

**Canlı doğruluk.**
- `segment_forecast_metrics(target_bin = saat başı, horizon_min, model_version, served, n, mae_kmh, rmse_kmh,
  class_acc, macro_f1, class_within1, jam_precision, jam_recall, jam_n, jam_mae_kmh, persistence_mae_kmh,
  persistence_jam_mae_kmh)`.
- Segment başına satır yok. 90 günden eskisi her turda silinir: 8 ufuk × 24 × 90 = 17.280 satır, ~3,7 MB (indeksler dahil).
- Persistence, aynı saatte aynı segmentlerde origin bin'inin gerçek hızıdır.
- **Yoğun tanımı değişti (2026-12-21, Faz 6b2; migration yok).** `jam_*` kolonları gerçek sınıfı ≥ 4 olan
  (4 Yoğun + 5 Çok Yoğun, İBB canlı haritasının eşlemesi) segment-binleri sayar. Bu sürüm Pi'ye deploy edilene
  kadar yazılan satırlar ≥ 3'le (3 Akıcı da yoğun) hesaplandı. Kolon adları korundu, eski satırlar yeniden
  hesaplanmaz: geçiş anını (deploy zamanı) bilerek karşılaştırın, `jam_*` ortalamasını geçişin iki yanından
  karıştırmayın. Backtest raporu (`format_report`) kırılımı artefakt meta'sındaki `jam_min_class`'tan okur;
  alanı olmayan eski artefakt ≥ 3'le eğitildiği için başlığı "1–2 / 3–5" yazar.

```sql
SELECT horizon_min, served, sum(n) n, round((sum(n * mae_kmh) / sum(n))::numeric, 2) mae,
       round((sum(n * persistence_mae_kmh) / sum(n))::numeric, 2) persistence
FROM segment_forecast_metrics WHERE target_bin > now() - interval '24 hours' GROUP BY 1, 2 ORDER BY 1;
```

**Sorun giderme.**
- `son bin kapsaması %N` warning'i: `aggregate_segment_bins` gecikmiş ya da TKM kısmi. `data_stale` ve
  `job_stale:aggregate_segment_bins` alarmlarına bakın.
- Tahmin turu atlanıyorsa (`önceki tur sürüyor`): bir tur 15 dk'yı aşmış demektir. `panel_seconds` ve
  `predict_seconds` `/meta`'da görünür.
- TKM 5 sınıf döndürür (2026-11-23 → 12-20 bin deposunda 5. sınıf %1,1, medyan 7 km/s). Mevcut artefakt 3
  eşikle yalnız 1–4 üretir. Artefaktın `meta.json` → `classes` alanı (ve `/meta` → `classes`) üretilebilen
  sınıfları yazar; makro-F1 yalnız bunlar üzerinden hesaplanır. `classes` alanı olmayan eski artefaktta küme
  eşik sayısından çıkarılır. `cli train` ve trainer 2026-12-21'den (Faz 6c) beri varsayılan olarak 5 sınıf
  (4 eşik) öğrenir; 3 eşikli eski düzen `--n-classes 4`. Canlı metriklerde 4 ve 5 yoğun (≥ 4) kümesinde sayılır.

**Harita (frontend).** Canlı haritanın altındaki ufuk seçici: "Şimdi" (canlı) + 8 ufuk. Seçilen ufkun
`/segments/forecast?horizon=` yanıtı 5 dk'da bir yenilenir. Bilgi şeridi "Tahmin: HH:MM için · sürüm · son
güncelleme · tahminci" gösterir. Ufukta tahmin yoksa (404: Redis kopyası 1 saatten eski) ya da istek hata verirse
harita canlı veriyi gösterir, şerit "… · canlı gösteriliyor" der. Sınıf → renk / etiket eşlemesinin tek kaynağı
`frontend/src/utils/congestion.js`: canlı harita, tahmin ufukları, lokasyon tahminleri (harita + panel) ve
karşılaştırma sayfası buradan okur. Etiketler ve renkler İBB canlı haritasının eşlemesi (Faz 6b2):
1 Serbest `#77b791` · 2 Açık `#4d8463` · 3 Akıcı `#f9a346` · 4 Yoğun `#d85050` · 5 Çok Yoğun `#842320`.
Popup çubuğu sınıf / 5. Etiketler sınıf renginde çip (metin sınıf rengiyle yazılmaz: koyu temada 5, açık temada
1 ve 3 okunmuyordu). Koyu ve uydu katmanında Çok Yoğun segmentlerin altına açık kontur (`#ffe4e1`, ayrı
`segment-casing` pane'i) çizilir; bordo koyu yolda görünmüyordu. "Veri yok" `#8b93a1`.

**Lokasyon tahminlerinin sınıfı.** Lokasyon modeli yoğunluk endeksi verir (`density_index = 1 − hız / 120`).
Frontend hızı lokasyonun serbest akış hızına böler ve oranı `RATIO_BOUNDS` (0,96 / 0,84 / 0,365 / 0,20;
congestion.js) ile 5 sınıfa çevirir. Serbest akış `/api/v1/locations` → `free_flow_kmh`: son 28 günün
`tkm_segment` saatlik ölçülmüş hızının p90'ı (en az 50 saat). Az veride `null` → eski yoğunluk eşikleri
(0,25 / 0,5 / 0,75 → 1–4). Kontrol: `curl -s https://traffic.oguzhangokcekoca.com/api/v1/locations | jq '.[] | {code, free_flow_kmh}'`.

### Aylık trainer

Kod: `src/segment_forecast/trainer.py`, `cli trainer` / `cli evaluate-artifact`; compose `trainer` servisi
(`profiles: [train]`, `up` başlatmaz; `mem_limit: 3584m`, DB'ye yalnız `segment_geometry` için bağlanır);
zamanlama `deploy/systemd/traffic-segfc-trainer.{service,timer}`.

**Bir tur.**
1. `oom_score_adj=1000` (compose'da da). Host `MemAvailable` < `SEGFC_TRAINER_MIN_MEM_GIB` (4,0 GiB) ise tur
   atlanır, `Segment trainer atlandı` warning'i gider (Pi'de swap yok).
2. Geometri: `segment_geometry` tablosu (Pazartesi 04:00 senkronlanır) `SEGFC_GEOMETRY_PATH`'e atomik yazılır
   (`cli export-geometry` ile aynı sorgu). Komşuluk / uzunluk / ilçe özellikleri buradan gelir; grafsız aday
   şampiyona karşı yapısal dezavantajlı başlar.
   - DB'den alınamazsa (bağlantı hatası, boş tablo) var olan dosyayla devam edilir, `Segment geometrisi DB'den
     alınamadı` warning'i gider.
   - Dosya da yoksa eğitim yapılmaz: durum `atlandı`, `Segment trainer atlandı — geometri yok` warning'i. Grafsız
     eğitim yalnız açık `--allow-no-geometry` bayrağıyla.
   - Kaynak ve kapsama (`13.534/14.246 segmentin geometrisi var` gibi) `report.md`'de ve `segfc:trainer:last` →
     `geometry`'de.
3. Son `SEGFC_TRAINER_DAYS` (120) gün: deponun son tam gününde biter, < 20 saatli günler dışarıda (baş/son
   kırpılır, aradakiler maskelenir). Depoda daha az gün varsa olan kadarıyla eğitilir.
4. `train(n_classes=5, max_train_rows=SEGFC_TRAINER_MAX_TRAIN_ROWS, make_latest=False)`: yeni sürüm klasörü
   yazılır, `LATEST`'e dokunulmaz. Backtest'in test örnekleri (son 7 gün, refit öncesi model / persistence /
   profil tahminleri + gerçek; ufuk başına 100 bin) `backtest_samples.parquet` olarak artefakta girer.
5. Karşılaştırma (`evaluate_artifact`): şampiyon (`LATEST`) yalnız kendi `data_end`'inden sonraki origin'lerde,
   adayın aynı (segment, origin) satırlarında yeniden tahmin edilir. Şampiyonun profili değerlendirme
   başlangıcına kadarki 56 günle bellekte yenilenir (diske yazılmaz). İki taraf da kendi `meta.serving`'indeki
   tahminciyle (ufuk başına %2 kuralı uygulanmış haliyle) ölçülür.
   - Şampiyonun eğitim sonrası aralığı < 6 gün (`SEGFC_TRAINER_MIN_DECISION_DAYS`) → **karar yok**.
   - Sunulan MAE'lerin ufuk ortalaması şampiyondan ≥ %2 (`SEGFC_TRAINER_MIN_IMPROVEMENT`) iyi → **terfi**:
     `activate` (manifest doğrulanır, `LATEST` atomik) + B2 yedeği (`backup_segment_artifact` yolu,
     `models/segment/<sürüm>/`). Worker yeni sürümü bir sonraki tahmin turunda restart'sız yükler.
   - Değilse **terfi yok**: aday klasörü kalır, `LATEST` değişmez.
   - Aktif şampiyon yoksa aday doğrudan terfi eder.
6. Rapor: adayın `report.md`'sine "Trainer kararı" bölümü (geometri kaynağı ve kapsaması, ufuk başına n, iki
   tarafın sunulan MAE'si, fark, tepe RSS, süre); Redis `segfc:trainer:last` (JSON, 120 gün TTL) ve kalıcı kopyası
   `<SEGFC_ARTIFACTS_DIR>/trainer_last.json`; bildirim (`Segment trainer: terfi` / `terfi yok` / `karar yok`
   bilgi, atlandı / başarısız warning; kanal yoksa log).
7. Sürüm temizliği: artefakt kökünde en yeni `SEGFC_TRAINER_KEEP_VERSIONS` (3) sürüm (`meta.json` → `created_at`)
   + aktif (`LATEST`) + değerlendirmede kullanılan şampiyon dışındaki sürüm klasörleri silinir (eğitim başarısız
   olsa da). `meta.json`'u olmayan klasörlere ve B2 yedeklerine dokunulmaz; silinenler `segfc:trainer:last` →
   `pruned`.

**Zamanlama.** Timer ayın 2–8'i arasında Salı–Cumartesi her gün 01:30 UTC'de tetikler. Servis
`--once-per-month` ile çalışır: bu UTC ayında başarılı tur varsa hiçbir şey yapmadan çıkar. Böylece tur ayın 2'sinden
sonraki ilk Salı–Cumartesi gecesi koşar; Pazar 02:00–04:00 (lokasyon retrain'i, tablo yedeği, tatbikat) ve
Pazartesi 02:40 (profil yenileme) job'larıyla çakışmaz. Bellek yüzünden atlanan ya da başarısız tur ertesi gece
yeniden denenir. `Persistent=false`: Pi kapalıyken kaçan tetikleme açılışta (ör. Pazar gecesi) çalışmaz.
120 günlük tur Mac'te arm64 konteynerde (4 iş parçacığı) 22–28 dk sürdü; Pi 5'te 3 iş parçacığıyla daha uzun
sürer (ölçülmedi: ilk elle turun `duration_s`'i). `TimeoutStartSec=6h`.

**Kurulum (Pi host'u, bir kez).** Unit dosyaları deploy'la kopyalanmaz:
```bash
# Mac'te (repo kökü)
scp deploy/systemd/traffic-segfc-trainer.service deploy/systemd/traffic-segfc-trainer.timer <pi>:/tmp/
# Pi'de; deploy dizini /home/www/traffic-prediction değilse service'teki WorkingDirectory'yi düzeltin
sudo install -m 644 /tmp/traffic-segfc-trainer.service /tmp/traffic-segfc-trainer.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now traffic-segfc-trainer.timer
systemctl list-timers traffic-segfc-trainer.timer        # NEXT: ayın 2–8'inde ilk Salı–Cumartesi 01:30 UTC
systemd-analyze calendar 'Tue..Sat *-*-02..08 01:30:00 UTC'
```

**Elle çalıştırma** (deploy dizininde; `GITHUB_REPOSITORY` compose'un imaj adı için):
```bash
cd /home/www/traffic-prediction
export GITHUB_REPOSITORY=oguzhangkckc/python-traffic-prediction
free -h                                                                    # available ≥ 4,0 GiB olmalı
docker compose -f docker-compose.prod.yml --profile train run --rm trainer
# ya da timer'ın yaptığı gibi: sudo systemctl start traffic-segfc-trainer.service && journalctl -u traffic-segfc-trainer -f
docker exec traffic_redis redis-cli GET segfc:trainer:last | jq '{run_at, status, evaluation: .evaluation | {decision, reason, candidate_mae, champion_mae}, active, peak_rss_mb, duration_s}'
```
Seçenekler: `--no-backup`, `--days`, `--max-train-rows`, `--threads`, `--skip-mem-check` (bellek kapısını atlar;
yalnız diğer konteynerler düşükken), `--once-per-month`, `--allow-no-geometry` (geometri hiç yoksa grafsız eğit;
aday şampiyona karşı dezavantajlı olur). Tur sürerken deploy etmeyin: deploy'daki
`docker compose down` trainer konteynerini de durdurur (`docker ps --filter name=trainer`).

**Adayı elle karşılaştırma / terfi.** Trainer dışında eğitilmiş artefaktta `backtest_samples.parquet` yoktur,
karşılaştırma "karar yok" der. Trainer'ın bıraktığı bir adayı sonradan (ör. şampiyonun 6 günü dolunca) yeniden
değerlendirmek:
```bash
docker compose -f docker-compose.prod.yml run --rm worker python -m src.segment_forecast.cli evaluate-artifact --version <aday>            # yalnız rapor
docker compose -f docker-compose.prod.yml run --rm worker python -m src.segment_forecast.cli evaluate-artifact --version <aday> --promote  # terfiyse activate + B2
```

**Geri alma.**
- Önceki sürüme dön: `docker exec traffic_worker python -m src.segment_forecast.cli activate --version <önceki>`
  (önceki sürüm: adayın `report.md` → "Şampiyon" satırı ya da `segfc:trainer:last` → `champion`). Worker bir
  sonraki turda yükler. Sonraki trainer turu yeni adayı yine bu şampiyonla karşılaştırır.
- Trainer'ı durdur: `sudo systemctl disable --now traffic-segfc-trainer.timer` (monitor 35 gün sonra
  `segfc_trainer` warning'i verir; kalıcıysa `SEGFC_TRAINER_STALE_DAYS`'i büyütün).
- Tamamen kaldır: timer'ı durdurup `/etc/systemd/system/traffic-segfc-trainer.*` silin, `daemon-reload`.

**Disk.** Her sürüm klasörü ~71 MB (`backtest_samples.parquet` 10 MB dahil). Temizlik (adım 7) sonrası kökte en çok
5 sürüm kalır (son 3 + aktif + şampiyon; çoğu zaman bunlar örtüşür), ~0,35 GB. Silinen bir sürüm gerekirse B2'deki
`models/segment/<sürüm>/` yedeğinden (yalnız terfi etmiş sürümler yedeklenir) geri kopyalanır.

### Redis belleği

- Ayar: `maxmemory 512mb`, `maxmemory-policy volatile-lru` (compose; eskiden 256mb allkeys-lru). Konteyner sınırı
  768m, AOF yeniden yazma fork'u için pay bırakır.
- `volatile-lru` yalnız TTL'li anahtarları atar. ARQ kuyruğu gibi TTL'siz anahtarlar hiç atılmaz; bellek
  bunlarla dolarsa yazmalar reddedilir.
- Heartbeat (30 gün), alarm durumu (7 gün), B2 indirme kesicisi ve backfill işaretleri de TTL'li. Bunlar da LRU
  adayıdır, asıl koruma pay bırakmaktır: segfc ~36 MB, tahmin önbelleği 5 dk TTL'li.
- monitor `used_memory` %70'i geçince `redis_memory` warning'i, %85'i geçince critical verir;
  `monitor:status` → `redis_used_pct`.
- Tahliyenin tek güvenilir işareti `INFO stats` → `evicted_keys` sayacıdır: atılan anahtar heartbeat ya da alarm
  durumunun kendisi olabileceği için onların yokluğundan anlaşılmaz. monitor her turda sayacı
  `monitor:redis_evicted_keys`'e yazar (TTL'siz, yani `volatile-lru` onu atamaz); sayaç artmışsa `redis_eviction`
  critical. `monitor:status` → `redis_evicted_keys`. Redis yeniden başlayınca sayaç sıfırlanır, monitor yeni
  değeri taban alır.
- `redis_eviction` gelince: `--bigkeys` ve `segfc:*` boyutlarına bakın (aşağıda). Kesicinin (`b2dl:*`) ve
  heartbeat'lerin (`job:last_ok:*`) yerinde olup olmadığını kontrol edin. Bir sonraki job turu heartbeat'i yeniden
  yazar.

```bash
docker exec traffic_redis redis-cli CONFIG GET maxmemory-policy          # volatile-lru
docker exec traffic_redis redis-cli INFO memory | grep -E "used_memory_human|maxmemory_human"
docker exec traffic_redis redis-cli INFO stats | grep evicted_keys       # artmamalı
docker exec traffic_redis redis-cli GET monitor:redis_evicted_keys       # monitor'ün son gördüğü değer
docker exec traffic_redis redis-cli --bigkeys
docker exec traffic_redis sh -c 'redis-cli --scan --pattern "segfc:*" | while read k; do echo "$k $(redis-cli MEMORY USAGE "$k") $(redis-cli TTL "$k")"; done'
```

## Saklama süreleri

| Veri | Süre | Mekanizma |
|---|---|---|
| `segment_traffic` (ham, ~1 dk) | B2'de doğrulanan saat `ARCHIVE_RETENTION_HOURS` (24 sa) sonra silinir; doğrulanmamış saat silinmez | `cleanup_archived_data` (:30, `drop_chunks`, olmazsa satır DELETE). `enforce_retention_backstop` (:40): `ARCHIVE_BACKSTOP_DAYS`'ten (10 gün) eski saatleri yalnız doğrulanmış ya da geçerli yerel kopyası varsa siler, ayrıca disk acil durumu. Native retention yok (0018 kaldırdı). Yukarıdaki "Arşiv" |
| `segment_traffic_15m` | 21 gün | TimescaleDB retention politikası (0015) |
| `predictions` | 180 gün (`created_at`) | TimescaleDB retention politikası (0023, Faz 7a). Okuyanların en uzun penceresi 8 gün: `compute_forecast_metrics` son 7 yerel gün, takas kontrolü 7 gün, `/comparison` 24 sa |
| `segment_forecast_metrics` | 90 gün | `evaluate_segment_forecasts` her saat siler |
| `location_forecast_metrics` | süresiz | günde ~36 satır (12 lokasyon × 3 ufuk); Faz 8 doğruluk raporunun kaynağı |
| `traffic_measurements`, `weather_data` | süresiz | eğitim geçmişi (lokasyon modelleri bunlardan eğitilir) |
| `archive_state` | süresiz | saat başına bir satır; `lost` terminal |
| `model_registry` + lokasyon model dosyaları | lokasyon başına son `RETRAIN_KEEP_VERSIONS` (3) + aktif | haftalık retrain'in budaması; B2 yedekleri silinmez |
| Segment artefaktları (`SEGFC_ARTIFACTS_DIR`) | son `SEGFC_TRAINER_KEEP_VERSIONS` (3) + aktif + şampiyon | aylık trainer'ın tur sonu temizliği; B2 yedekleri silinmez |
| Yerel arşiv kopyaları (`ARCHIVE_LOCAL_DIR`) | `ARCHIVE_LOCAL_KEEP_DAYS` (35 gün) | disk %80'i aşarsa doğrulanmış kopyalar erken silinir |
| Bin deposu (`SEGFC_BINS_DIR`) | süresiz | `merge_day` kısaltmaz; elle `--overwrite` |
| `traffic_locations`, `tunnel_segments`, `segment_geometry`, `calendar_overrides` | süresiz | küçük tablolar |
| B2 (`traffic-archive`) | süresiz | uygulama silmez; bucket lifecycle kuralı repoda yönetilmiyor |

Tablo boyutları ve retention işlerinin son durumu:
```bash
docker exec -i traffic_timescaledb sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB"' <<'SQL'
SELECT hypertable_name, pg_size_pretty(hypertable_size(format('%I', hypertable_name)::regclass)) AS boyut
FROM timescaledb_information.hypertables ORDER BY hypertable_size(format('%I', hypertable_name)::regclass) DESC;
SELECT j.hypertable_name, j.config->>'drop_after' AS drop_after, s.last_run_status
FROM timescaledb_information.jobs j LEFT JOIN timescaledb_information.job_stats s USING (job_id)
WHERE j.proc_name = 'policy_retention';
SQL
```

## Bellek bütçesi (Pi)

Pi 5'te 7,8 GiB RAM var; 2026-12-20'de worker sınırı 1536m iken 4,1 GiB boştaydı. `mem_limit` bir tavandır,
ayrılmış bellek değildir: konteyner sınırı aşarsa çekirdek o konteynerin içinden süreç öldürür.

| Bileşen | Sınır / ayar | Not |
|---|---|---|
| `traffic_timescaledb` | `mem_limit: 2g` | shared_buffers 384MB, maintenance_work_mem 192MB, work_mem 12MB (sorgu düğümü başına, en çok 40 bağlantı); effective_cache_size 1GB yalnız planlayıcı ipucu |
| `traffic_redis` | `mem_limit: 768m` (eskiden 384m) | maxmemory 512mb (volatile-lru; eskiden 256mb allkeys-lru) + AOF yeniden yazma payı; yukarıdaki "Redis belleği" |
| `traffic_api` | `mem_limit: 1g` | modelleri okur; önbellekte olmayan tahmini istekte üretir |
| `traffic_frontend` | `mem_limit: 128m` | nginx |
| `traffic_migrate` | `mem_limit: 512m` | tek seferlik; api ve worker başlamadan biter, toplama girmez |
| `traffic_worker` | `mem_limit: 2560m` (eskiden 1536m) | aşağıdaki kalemler aynı sınırı paylaşır; `MALLOC_ARENA_MAX=2`, `ARROW_DEFAULT_MEMORY_POOL=system` |
| ├ worker süreci | — | ARQ + 25 job; boşta ~625 MB (2026-12, segment tahmini öncesi `docker stats`) |
| ├ segment tahmini (her 15 dk) | — | +378 MB kalıcı (model + 7 günlük panel + boosters), tur sırasında tepe +524 MB; toplam ~1,0 GB kalıcı, ~1,15 GB tepe (Linux arm64 konteynerde ölçüldü, 14.246 segment) |
| ├ segment profil yenileme (Pazartesi 02:40) | `PROFILE_CHUNK_ROWS=500` | ~30 sn boyunca tepe +271 MB |
| ├ DuckDB (backfill, her saat :25) | `SEGFC_DUCKDB_MEMORY_LIMIT=512MB`, `SEGFC_DUCKDB_THREADS` ≤ 2 | saat dosyası başına sorgu; gerçek kullanım sınırın çok altında (Mac: 3,5M satırlık gün 32 MB sınırla toplandı) |
| └ retrain alt süreci (Pazar 02:00) | `oom_score_adj=1000` | import tabanı ~257 MB (Mac); derin backfill'in DuckDB'si de bu süreçte, eğitimden önce (≤ 512MB); tepe `retrain:last_report` → `peak_rss_mb`. Eskiden worker içinde toplam tepe 1419 MB'tı |
| Toplam sınır | 6528 MiB (6,4 GiB) | 2048 + 768 + 1024 + 2560 + 128; işletim sistemi, Docker ve sayfa önbelleğine ~1,4 GiB kalır |
| `trainer` (aylık, `--profile train`) | `mem_limit: 3584m` (3,5 GiB; ilk ölçümde 3g), `oom_score_adj: 1000` | sürekli değil, ayda bir gece (Mac'te 4 iş parçacığıyla 22–28 dk; Pi'de ölçülmedi). 120 gün × 14.245 segment, grafla, 1M örnek/ufuk: tepe RSS 2.817 MB, cgroup tepesi 2.826 MB (Linux arm64, `-m 3g --memory-swap 3g`); 3g'de pay %8'di, 3,5g'de ~760 MB. Toplama eklenince 9,9 GiB > 7,8 GiB: tur başlamadan host `MemAvailable` ≥ 4,0 GiB (`SEGFC_TRAINER_MIN_MEM_GIB`) ister. Gece 01:30'da worker boştadır (~0,6 GB, yukarıda); gün içindeki işler (segment tahmini 15 dk'da bir, :25 backfill) trainer'la aynı anda sürer |

En kötü durum Pazar 02:00–03:00: retrain alt süreci tepedeyken :25 backfill'i de DuckDB çalıştırır. Worker
sınırı aşılırsa çekirdek `oom_score_adj=1000` yüzünden alt süreci öldürür. Worker ve diğer job'lar sürer,
`Model yeniden eğitimi alt süreci sonuçsuz bitti` warning'i gider (exit -9). `MALLOC_ARENA_MAX=2`, glibc'nin
iş parçacığı başına açtığı arena sayısını 2 ile sınırlar. LightGBM, DuckDB ve `asyncio.to_thread`
iş parçacıklarının bıraktığı bellek dağınık arenalarda kalıp RSS'i şişirmez; karşılığında biraz CPU harcanır.
Alt süreç bu değişkeni worker'dan miras alır.
`ARROW_DEFAULT_MEMORY_POOL=system`: pyarrow'un varsayılan mimalloc havuzu parquet okumalarından sonra belleği
işletim sistemine geri vermiyor. Segment paneli 7 günlük depo okununca kalıcı +286 MB idi, system havuzuyla +86 MB
(panelin kendisi 46 MB). Ölçüm: aynı imaj, Linux arm64, `--memory 2560m`, `MALLOC_ARENA_MAX=2`.

```bash
docker stats --no-stream traffic_worker traffic_timescaledb traffic_api traffic_redis traffic_frontend
docker inspect traffic_worker --format '{{.HostConfig.Memory}}'     # 2684354560 (= 2560m)
docker exec traffic_worker env | grep MALLOC_ARENA_MAX                # MALLOC_ARENA_MAX=2
docker exec traffic_worker env | grep ARROW_DEFAULT_MEMORY_POOL       # ARROW_DEFAULT_MEMORY_POOL=system
docker inspect traffic_redis --format '{{.HostConfig.Memory}}'      # 805306368 (= 768m)
# retrain sırasında (Pazar 02:00–03:00): alt sürecin pid'i ve oom_score_adj'i (1000 beklenir)
docker exec traffic_worker sh -c 'for p in /proc/[0-9]*; do grep -aq "spawn_mai[n]" "$p/cmdline" 2>/dev/null && echo "$(basename "$p") $(cat "$p/oom_score_adj")"; done'
```
Worker'ın belleğini monitor izler (`worker_memory`, %70 warning, %85 critical; yukarıdaki alarm tablosu).
Günlük tepeler Faz 8 raporu için Redis'te tutulur:
`docker exec traffic_redis redis-cli --raw GET monitor:status | python3 -c "import json,sys; print(json.load(sys.stdin)['worker_memory'])"`.
2026-12-21'den beri açık worker'da tur RSS'i 548 → 712 MB arttı; tepeler sızıntı mı yoksa veri büyümesi mi
olduğunu ayırmak için.

Sınırı değiştirmeden önce `free -h` ile Pi'nin boş belleğine bakın; sürekli çalışan konteynerlerin sınır
toplamı 7,8 GiB'ı geçmemeli. Trainer bu kuralın tek istisnası: sınırlar toplamı RAM'i aşar, ama diğer
konteynerler sınırlarının altında çalıştığı sürece (`free -h` → available) yer var; kapı bunu tur başında ölçer.

**Trainer'ın belleği (120 gün, Faz 6c ölçümü).** Panel S × T = 14.245 × 11.520 hücre: hız float32 626 MB, oran
626 MB, yoğunluk sınıfı 156 MB, profil bankası (17 blok, float16) 443 MB; bağlamdan sonra kalıcı ~2,1 GB.
Önceden bunlara tam boy geçiciler ekleniyordu ve tur 3g'de bağlam kurulurken OOM oluyordu:
- `fit_class_thresholds`: +3,5 GB → satır parçalarıyla +0,25 GB;
- anomali matrisi A (+626 MB kalıcı): artık tutulmuyor, gereken kolonlarda R − profil;
- ilçe/şehir anomalisi, oran istatistikleri: tam boy kopyalar → kolon/satır parçaları;
- `build()` içindeki `cc.astype(float32)`: her özellik üretiminde +626 MB;
- bir ufkun test dizileri ve booster'ı sonraki ufkun eğitimine kadar yaşıyordu → ufuk sonunda bırakılır;
- eğitim matrisi: özellik sözlüğü + `column_stack` kopyası → önceden ayrılmış matrise yerinde doldurma.

Hepsi aynı sayıları üretir (refaktör öncesi çıktılarla bit düzeyinde karşılaştırıldı). Tepe, backtest ufuklarının
eğitiminde oluşur: taban ~2,6 GB (ufuklar boyunca ~40 MB sürünür) + ufuk başına ~0,2 GB geçici (eğitim matrisi +
LightGBM Dataset). Örnek sayısı yalnız bu geçici kısmı etkiler; 750k yaklaşık 50 MB kazandırır (hesap, ölçülmedi).
Ölçüm grafla yapıldı (13.008 aşağı akış kenarı); grafsız tur daha az
bellek kullanır, Pi'deki ilk turun tepesi bu yüzden geometriyle ölçülmeli. OOM olursa (`Segment trainer'ın önceki turu
yarıda kaldı` warning'i) önce `SEGFC_TRAINER_MAX_TRAIN_ROWS=750000`, sonra `SEGFC_TRAINER_DAYS=90`.

## Geri dönüş ve şema

Migration'lar yalnız ekleme yapar (yeni tablo / kolon / indeks / politika), eski kod yeni şemayla çalışır. Prod
şeması asla downgrade edilmez.

Önceki imaja dönülünce DB, kodun bilmediği bir revision'da kalır (ör. `alembic_version=0023`, eski imajda 0023
yok). `src.scripts.migrate` bunu tanır (Faz 7.6):
- **Uyarı logu:** "DB şeması bu imajın kodundan ileride: DB'deki revision … bu imajda yok … şema geri ALINMIYOR".
- **Exit 0:** `api` ve `worker` başlar.
- **Dokunulmayanlar:** ne `upgrade`, ne `stamp base` / self-heal (`alembic_version`'ı geri çekerdi).
- **İleri dönüş:** ileri sürüme dönülünce migrate normal çalışır.
- **Kontrol:** `docker logs traffic_migrate | grep -i ileride`.

İmaj etiketine geri dönüş ve smoke test: "Deploy ve geri dönüş".

### Taban imaj (Debian sürümü)

`Dockerfile` `python:3.11-slim-trixie` (Debian 13). `python:3.11-slim` etiketi yeni bir Debian sürümüne
geçince `postgresql-client` (tablo yedeğindeki `pg_dump`) majörü ve sistem kütüphaneleri sessizce değişirdi.
2026-12'de imaj: Debian 13, `pg_dump` 17.12, Python 3.11.18, rclone 1.76.1.

`pg_dump` sunucudan (TimescaleDB pg16) eski olamaz; 17 ≥ 16 uygun. Debian'ı yükseltmek için:
1. `Dockerfile`'da etiketi değiştir (ör. `-forky`).
2. Yerelde derle, `pg_dump --version` ve `pytest tests/unit` (konteyner içinde) çalıştır.
3. Tablo yedeği tatbikatı yap: `python -m src.scripts.archive.metadata_backup restore --date … --dry-run`.
4. PR'da belirt.

## Deploy ve geri dönüş

`main`'e her push: GitHub Actions arm64 imajları derler, GHCR'a `latest` ve `sha-<7 karakter>` etiketiyle iter,
Tailscale üzerinden Pi'ye `docker-compose.prod.yml`, `docker/init.sql`, `deploy/deploy.sh` ve
`deploy/smoke_test.py`'yi kopyalar ve `deploy/deploy.sh sha-<kısa sha>`'yı çalıştırır. Betiğin adımları:

1. **Trainer beklenir.** Aylık segment trainer'ı çalışıyorsa (compose etiketi `service=trainer`) en çok 90 dk
   beklenir. Hâlâ sürüyorsa deploy hiçbir şeyi değiştirmeden durur. Trainer bitince job'u yeniden çalıştır.
2. **İmajlar çekilir.** Etiket yoksa ya da GHCR'a erişilemiyorsa deploy burada durur, hiçbir şey değişmez.
3. **Geri dönüş hedefi belirlenir.** `.deploy_state`'teki `current` kullanılır. İlk etiketli deploy'da dosya yoktur;
   o anda çalışan imajlar `predeploy` olarak etiketlenir.
4. **Kaldırılır:** `IMAGE_TAG=<etiket> docker compose up -d --remove-orphans`. `down` yok: DB ve Redis yeniden
   başlamaz, çalışan bir trainer'a dokunulmaz (`run` ile açılan konteyner orphan sayılmaz). migrate her deploy'da
   koşar.
5. **Smoke test** (`deploy/smoke_test.py`, 5 dk). Geçme koşulu: `/api/v1/health` 200 ve `data_age_seconds` < 600.
   Deploy öncesinde Redis'te `segfc:meta` varsa `/api/v1/segments/forecast/meta` de 200 dönmeli. Ardından worker
   `running` olmalı. Deploy'dan önce de health ya da veri tazeliği bozuksa (TKM kesintisi gibi) veri yaşı bu deploy'u
   ölçmez; o turda yalnız health 200 (+ meta) aranır ve özete yazılır.
6. **Sonuç:**
   - **Başarılı:** `.deploy_state` ilerler (`current` = yeni, `previous` = eski). Yerel `latest` etiketi yeni imaja
     taşınır, `deploy:last` `ok` olur. Yalnız canlıdaki etiket ile geri dönüş hedefinin imajları tutulur.
   - **Başarısız:** önceki etikete dönülür (`IMAGE_TAG=<önceki> up -d`) ve smoke test yeniden koşar. `deploy:last`
     `rolled_back` (ya da `rollback_failed` / `failed`) olur, job kırmızı biter, ne olduğu job özetine yazılır.
     Monitor `deploy_rollback` alarmı verir. DB yeni migration'da kalsa da eski imajın migrate'i uyarıyla geçer
     ("Geri dönüş ve şema").

**Yerel `latest`, GHCR'ın `latest`'i değildir.** Compose imajları `${IMAGE_TAG:-latest}` ile adlandırır. Etiketsiz
komutlar (systemd trainer, elle `docker compose up -d`) yerel `latest`'i alır; deploy onu her seferinde canlıdaki
etikete eşitler. Pi'de `docker compose pull` çalıştırma: yerel `latest`'i GHCR'ın en son derlemesiyle ezer ve
sonraki elle `up` o sürümü kaldırır.

**Durum dosyası ve son kayıt:**
```bash
cd /home/www/traffic-prediction
cat .deploy_state                      # current=sha-…  previous=sha-…  at=…
docker exec traffic_redis redis-cli --raw GET deploy:last   # {"tag","sha","status","rollback","reason","at","trigger"}
docker images ghcr.io/oguzhangkckc/python-traffic-prediction/traffic-api --format '{{.Tag}} {{.CreatedSince}}'
```

### Workflow kırmızı ama Pi'de deploy sürmüş olabilir

`deploy.sh` SSH bağlantısı koparsa (Tailscale kesintisi) ölmez: SIGHUP ve SIGPIPE yok sayılır, çıktı
`.deploy.log`'a da yazılır. Bağlantı kopunca GitHub job'u hata verir, Pi'deki betik ise smoke test, geri dönüş ve
durum yazımı dahil sonuna kadar çalışır. Sonucu job değil Pi söyler:
```bash
cd /home/www/traffic-prediction
cat .deploy_state                                            # canlıdaki etiket (current) ve geri dönüş hedefi
docker exec traffic_redis redis-cli --raw GET deploy:last    # status: ok | rolled_back | rollback_failed | failed
grep '^SUMMARY|' .deploy.log; tail -40 .deploy.log           # son deploy'un tam çıktısı (her deploy'da yenilenir)
pgrep -af deploy/deploy.sh                                   # hâlâ sürüyorsa (trainer beklemesi ya da smoke) bekle
```
`deploy:last`'in `at`'i job'un başlangıcından eskiyse betik o tura hiç başlamamış demektir; workflow'u yeniden
çalıştır.

### Belirli bir etikete elle dönmek ya da ilerlemek

GitHub → Actions → **Deploy to Server** → **Run workflow** → `main`, **tag** alanına etiketi yaz (ör.
`sha-1a2b3c4`). Derleme atlanır, yalnız deploy adımları o etiketle koşar; smoke test ve geri dönüş aynıdır. CLI ile:
```bash
gh workflow run deploy.yml --ref main -f tag=sha-1a2b3c4
gh run watch "$(gh run list --workflow deploy.yml --limit 1 --json databaseId -q '.[0].databaseId')"
```
Etiketler: `.deploy_state`, GitHub'daki paket sayfası (Packages → traffic-api) ya da commit listesi
(`sha-` + commit'in ilk 7 karakteri). Elle dönülen eski etiket canlıda kaldıkça bir sonraki `main` push'u yine en
son derlemeyi deploy eder.

**GitHub'a erişilemiyorsa** Pi'de aynı betik:
```bash
cd /home/www/traffic-prediction
bash deploy/deploy.sh sha-1a2b3c4          # ya da ilk etiketli deploy öncesindeki imajlar için: predeploy
```

### Ağ değişikliği

Compose ağının alt ağı / sabit IP'leri / MTU'su değişirse `up -d` var olan ağı yeniden kuramaz (eskiden her deploy
`down` yapıyordu). Böyle bir değişiklikten sonra bakım penceresinde bir kez:
`docker compose -f docker-compose.prod.yml down && IMAGE_TAG=$(sed -n 's/^current=//p' .deploy_state) docker compose -f docker-compose.prod.yml up -d`.
`down` volume'leri silmez. Trainer çalışıyorsa önce bitmesini bekle.

### GHCR (public paketler)

`traffic-api` ve `traffic-frontend` paketleri public (Faz 7.1). Pi'de `docker login` yok, PAT süresi derdi yok.
Paketler private'a dönerse deploy imaj çekme adımında durur, hiçbir şey değişmez. Pi'de saklı eski bir GHCR kimliği
(`docker login` kalıntısı) PAT silinince anonim çekmeyi de bozar: `docker logout ghcr.io`,
`grep -c ghcr.io ~/.docker/config.json` 0 olmalı. İmajlarda sır yok: api imajı
repo içeriğinden derlenir (`.dockerignore` tüm `.env*` dosyalarını dışarıda tutar, repo zaten public). Frontend
imajında yalnız `VITE_API_URL` ve `VITE_CARTO_API_KEY` var, ikisi de sitenin JS'inde zaten açık.

### Portlar ve ufw

api `127.0.0.1:8001`, frontend `127.0.0.1:8002` (nginx yalnız 127.0.0.1'e proxy eder). Docker yayınlanan portları
kendi iptables kurallarıyla açar ve **ufw'yi atlar**: `ufw` yalnız 22/tcp'ye izin verse de `8001:8000` biçimindeki
bir yayın tüm arayüzlerde dışarıya açık olurdu. Yeni bir port yayınlanacaksa hep `127.0.0.1:` önekiyle yaz.
Kontrol: `sudo ss -ltnp | grep -E ':800[12] '`, iki satırda da `127.0.0.1` görünmeli.

## Sürüm sabitleme ve yükseltme (TimescaleDB, Redis)

`docker-compose.prod.yml` iki imajı tag + digest ile sabitler (Faz 7.2):
- `timescale/timescaledb:2.29.1-pg16@sha256:252a443e…`: PostgreSQL 16.14, Alpine.
- `redis:7.4.10-alpine@sha256:e7723ff7…`.

Digest varken Docker tag'e bakmaz; tag okunabilirlik içindir. Normal bir deploy bu iki konteyneri yeniden
başlatmaz. Yalnız compose'daki satırları değişirse yeniden oluşturulurlar.

**Yeni digest'i bulmak** (Mac'te ya da Pi'de):
```bash
docker buildx imagetools inspect timescale/timescaledb:2.30.0-pg16 | sed -n 3p    # Digest: sha256:…
docker buildx imagetools inspect redis:7.4.11-alpine | sed -n 3p
```

### TimescaleDB yükseltmesi

PostgreSQL majörü (`-pg16`) bu prosedürle değişmez; majör yükseltme `pg_upgrade` / dump-restore ister, ayrı iş.
1. **Yedek.** Haftalık tablo yedeğinin güncel olduğuna bak ("Tablo yedeği"). Asıl geri dönüş yolu volume'ün fiziksel
   kopyasıdır: DB'yi durdurup kopyalar, kesinti birkaç dakikadır. Önce yer olup olmadığına bak:
   ```bash
   cd /home/www/traffic-prediction
   docker system df -v | grep timescaledb_data; df -h /
   docker compose -f docker-compose.prod.yml stop worker api timescaledb
   docker run --rm -v traffic-prediction_timescaledb_data:/v:ro -v "$HOME:/b" alpine \
     tar czf /b/timescaledb_data_$(date +%F).tgz -C /v .
   docker compose -f docker-compose.prod.yml start timescaledb api worker
   ```
2. **Sürüm değişikliği.** `docker-compose.prod.yml`'de tag + digest'i değiştir, PR ile `main`'e al. Deploy yalnız
   `timescaledb`'yi yeniden oluşturur. İmaj önceki eklenti sürümlerinin `.so` dosyalarını da taşır; DB eski eklenti
   sürümüyle açılır.
3. **Eklentiyi güncelle.** Komut yeni bir oturumda ilk komut olmalı (`-X`: `.psqlrc` okunmaz):
   ```bash
   docker exec -i traffic_timescaledb sh -c 'psql -X -U "$POSTGRES_USER" -d "$POSTGRES_DB"' <<'SQL'
   ALTER EXTENSION timescaledb UPDATE;
   SELECT extversion FROM pg_extension WHERE extname = 'timescaledb';
   SQL
   docker compose -f docker-compose.prod.yml restart worker api
   ```
   Sonra `deploy` sonrası kontroller: health, `timescaledb_information.jobs` (retention / compression job'ları), bir
   saat sonra arşiv turu.
4. **Geri dönüş:**
   - **`ALTER EXTENSION`'dan önce:** compose'daki eski tag + digest'e dönmek yeter.
   - **Sonra:** eski imaj yeni eklenti sürümünü yükleyemez, eklenti downgrade'i desteklenmez. Ya ileri düzeltilir ya
     da 1. adımdaki volume kopyası eski tag + digest ile geri yüklenir (`stop timescaledb`, volume'ü boşalt,
     `tar xzf`, `start`).

### Redis yükseltmesi

Aynı majör/minör içinde (7.4.x) AOF/RDB biçimi aynıdır.
1. Tag + digest'i değiştir, PR ile al. Deploy yalnız `redis`'i yeniden başlatır. AOF açık (`--appendonly yes`):
   ARQ kuyruğu ve TTL'siz anahtarlar korunur. Birkaç saniyelik kesintide api önbelleksiz, worker yeniden bağlanır.
2. Geri dönüş: eski tag + digest. Minör ya da majör atlamada (7.4 → 8.x) yeni RDB biçimini eski sürüm okuyamaz;
   önce `docker exec traffic_redis redis-cli BGSAVE` ile `/data` kopyası al.
