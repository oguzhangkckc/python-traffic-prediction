# Faz 5 — ilk yeniden eğitim raporu

İlk gerçek koşu 2026-12-18 10:58 UTC'de dev'de yapıldı. Komut:

```
python -m src.scripts.retrain_models --report run1.json
```

Ortam: `MODELS_DIR` geçici bir klasör, `ARCHIVE_ENABLED=false` (B2'ye yükleme yok), dev DB.

- **Veri:** gerçek TKM verisi. `traffic_measurements` (`source='tkm_segment'`) 2026-11-14 11:00 → 2026-12-16 23:00 UTC aralığında, 12 lokasyonda 9.345 saat. Bunlar yerel `segment_bins` deposundan hesaplandı (Faz 3a/3b).
- **Hava:** Open-Meteo Archive; eksik saat 0.
- **Pi'deki ilk koşu:** kendi sayılarını Telegram özetine ve `retrain:last_report`'a yazar. O sonuç bu dosyaya ek olarak eklenmeli.

## Yöntem (kısaca)

- **Backtest penceresi:** son 14 gün (`RETRAIN_BACKTEST_DAYS`), lokasyonun son ölçümüne kadar.
  - 10 lokasyonda 2026-12-03 00:00 → 2026-12-17 00:00 UTC.
  - Kumkapı çiftinde 2026-12-02 22:00 → 2026-12-16 22:00, çünkü son ölçüm iki saat önce bitiyor.
- **Tahmin şekli:** her başlangıç saatinde canlıdaki gibi recursive tahmin.
  - Geçmiş = önceki 168 saat; eksik saat mevsimsel ortalamayla doldurulur.
  - Tahmin değeri bir sonraki adıma lag olarak beslenir.
  - Hava ve takvim bilinen değerlerle.
  - 1 sa ve 24 sa MAE (km/s), skor = iki MAE'nin ortalaması.
- **Üç aday aynı pencerede ve aynı saatlerde ölçüldü:**
  - **Mevcut model (şampiyon):** imajdaki `lightgbm_<KOD>_1.0.0`, 2025 İBB dedektör verisiyle eğitilmiş. Registry'ye `1.0.0` / `detector-2025` olarak kaydedildi.
  - **Challenger:** backtest öncesi veriyle eğitilen LightGBM.
  - **Mevsimsel profil:** challenger'ın eğitim aralığında (yerel saat, haftanın günü) ortalaması.
- **Terfi şartı:**
  - challenger 1 sa ve 24 sa'te **ikisinde de** profilden iyi;
  - skoru şampiyonunkinden en az %2 iyi (`RETRAIN_MIN_IMPROVEMENT`);
  - çiftte yön takası şüphesi yok.
  - Terfi eden model sonra **tüm** veriyle (backtest penceresi dahil) yeniden eğitilir ve aktif yapılır.
- **Eğitim örneği kuralı:** hedef ve 6 lag'in hepsi ölçülmüş, iki rolling penceresinin (24 sa, 168 sa) her biri ≥ %75 ölçülmüş olmalı. İnterpolasyon yok. Bu yüzden kurtarılmış 3 saatlik günler, kopuk lag'li saatler ve geçmişin ilk 7 günü örnek değildir.

## Eğitim günü ve örnek sayısı

| | Gün | Örnek |
|---|---|---|
| Geçmiş (günde ≥ 20 ölçülü saat) | 32 (Kumkapı gidiş 31) | — |
| Challenger (a) eğitimi: 2026-11-14 → backtest başı | 13 | 277 (Kumkapı 265, Kumkapı dönüş 263) |
| Terfi edenin son eğitimi (backtest dahil) | ~25 | 608 (Kumkapı 596) |

- **Eğitim neden 13 gün:** 32 günlük geçmişin 14 günü backtest'e gidiyor. Kalanın ilk 7 günü `lag_168` olmadığı için örnek olamıyor.
- **Varyant (b) değerlendirilmedi.** (b) Nisan–Temmuz 2026 dahil eğitimdir; dev'de 2026-11-14 öncesi veri yok, yani (b) ek örnek getirmiyordu ve kod bu durumda atlıyor. Nisan–Temmuz bin deposu Pi'ye kopyalanınca haftalık koşu (a) ile (b)'yi aynı backtest'te karşılaştırır. Seçim ve skorlar Telegram özetinde ve `retrain:last_report`'ta görünür.
- **Mevsim seçimi:** iki varyantın skoru karşılaştırılır, düşük olan seçilir (eşitlikte (a), yani Kasım+). Varsayılan (a) penceresi backtest öncesi son 90 gündür (`RETRAIN_RECENT_DAYS`); bugünkü veriyle bu "yalnız Kasım+" ile aynı aralık.

## Sonuçlar (MAE, km/s; 1 sa / 24 sa)

n1 ≈ 331–335, n24 ≈ 310–312 başlangıç saati.

| Lokasyon | Mevcut model (2025 dedektör) | Challenger | Mevsimsel profil | Karar |
|---|---|---|---|---|
| CAGLAYAN | 11.89 / 11.81 | **10.97 / 11.07** | 11.29 / 11.40 | **terfi** (şampiyondan %7.0 iyi) |
| CAGLAYAN_DONUS | 10.46 / 11.64 | 8.92 / 9.76 | **8.77 / 8.70** | şampiyon kaldı (profilden iyi değil) |
| D100_15TEMMUZ_AVRUPA | 5.93 / 6.44 | 6.76 / 6.95 | **5.41 / 5.34** | şampiyon kaldı |
| D100_15TEMMUZ_AVRUPA_DONUS | **7.41 / 8.65** | 9.44 / 12.10 | 9.45 / 9.61 | şampiyon kaldı |
| D100_KARTAL | 3.45 / 4.42 | 3.73 / 4.40 | **2.72 / 2.77** | şampiyon kaldı |
| D100_KARTAL_DONUS | 14.14 / 15.48 | 10.24 / 11.39 | **9.66 / 9.99** | şampiyon kaldı |
| D100_KOZYATAGI | **5.61** / 6.14 | 8.48 / 7.72 | 5.70 / **5.73** | şampiyon kaldı |
| D100_KOZYATAGI_DONUS | **5.51** / 6.82 | 6.00 / 6.76 | 6.24 / **6.05** | şampiyon kaldı |
| FSM_AVRUPA | 8.68 / 11.07 | **7.18 / 7.58** | 7.93 / 7.93 | **terfi** (%25.3) |
| FSM_AVRUPA_DONUS | 13.79 / 13.75 | 8.60 / 9.25 | **7.72 / 7.81** | şampiyon kaldı |
| KUMKAPI | 6.31 / 8.88 | **3.47 / 3.33** | 3.92 / 3.75 | **terfi** (%55.2) |
| KUMKAPI_DONUS | 4.61 / 4.56 | 1.81 / 1.44 | **1.12 / 1.14** | şampiyon kaldı |

Yeni sürüm `2026.12.18.1058`: CAGLAYAN, FSM_AVRUPA, KUMKAPI. Diğer 9 lokasyonda `1.0.0` aktif.

### Gözlemler

- **Mevcut modeller TKM hedefinde zayıf.**
  - 12 lokasyonun 9'unda iki ufukta da mevsimsel profilden kötü.
  - Yalnız 15 Temmuz dönüş iki ufukta da profilden iyi. Kozyatağı çiftinde 1 sa'te iyi, 24 sa'te kötü.
  - Sebep `yon_dogrulama.md`'deki seviye farkı: model dedektörün seviyesini öğrendi, hedef artık TKM.
- **Mevsimsel profil güçlü bir taban.** Challenger 13 günlük (277 örnek) eğitimle 3 lokasyonda profili geçebildi.
  - Ek denemede (scratch, commit'lenmedi) daha küçük bir LightGBM tutarlı fark yaratmadı; plandaki hiperparametreler korundu.
  - Persistence (son ölçülen değer) 1 sa ufkunda profilden belirgin kötü (ör. Kozyatağı 13.96 / 5.70).
  - Geçmiş uzadıkça, özellikle Nisan–Temmuz eklendiğinde, challenger'ın profili geçmesi beklenir. Bunu haftalık koşu ölçecek.
- **Kural profilden kötü bir şampiyonu tutabiliyor.** 4 lokasyonda challenger şampiyondan açıkça iyi ama profilden iyi değil, bu yüzden şampiyon kaldı:
  - CAGLAYAN_DONUS: skor 9.34 / 11.05;
  - KARTAL_DONUS: 10.82 / 14.81;
  - FSM_AVRUPA_DONUS: 8.93 / 13.77;
  - KUMKAPI_DONUS: 1.62 / 4.59.

  Bu, planın "hem mevcut modelden hem mevsimsel profilden daha iyi olmadan devreye girmez" şartının doğrudan sonucu. Aşağıda "Açık soru"ya bakın.

## Kumkapı

- **KUMKAPI (gidiş):** şampiyonun 24 sa MAE'si 8.88. Akşam TKM'de ~27 km/s, dedektörün 2025 en düşüğü 52 km/s; şampiyon akşamları yüksek tahmin ediyor (`yon_dogrulama.md`). Challenger 3.47 / 3.33 ile hem profili (3.92 / 3.75) hem şampiyonu (%55) geçti ve **terfi etti**. Planın öncelik verdiği seviye farkı bu lokasyonda kapandı.
- **KUMKAPI_DONUS:** TKM hızı neredeyse düz, profilin MAE'si 1.12 / 1.14. Challenger (1.81 / 1.44) şampiyondan (4.61 / 4.56) %65 iyi ama profili geçemedi; **şampiyon kaldı**. Canlıda bu yön 4.6 km/s civarı hata ile tahmin edilmeye devam ediyor.
- **Yön kapısı:** Kumkapı çifti 2025 dedektör profiline karşı **uyumlu** (Δr +0.36, ΔMAE +1.2 km/s, güncel 20/20 gün). Terfi engellenmedi.

## Kartal

- **Yön kapısı:** **belirsiz** (Δr +0.07, ΔMAE +0.1 km/s, güncel 20/20 gün). `yon_dogrulama.md`'deki sonuçla aynı (Δr +0.06): takas yönünde değil, ama düz eşleme de net ayrışmıyor. Kural yalnız "takas şüphesi"nde terfiyi durdurur; "belirsiz" engel değil. Bu koşuda Kartal'da terfi zaten çıkmadı.
- **D100_KARTAL:** üç aday da düşük hatalı. Profil açık ara en iyi (2.72 / 2.77); şampiyon 3.45 / 4.42, challenger 3.73 / 4.40. **Şampiyon kaldı.**
- **D100_KARTAL_DONUS:** şampiyon 14.14 / 15.48 ile en kötü lokasyon. TKM'de gece ~100 km/s, dedektörde 75–86 olduğu için seviye farkı burada en büyük. Challenger 10.24 / 11.39 ile %27 iyi ama profil 9.66 / 9.99; **şampiyon kaldı**. Planın öncelik verdiği iki lokasyondan bu ikincisi, mevcut kuralla düzelmiyor.
- **Canlı izleme:**
  - Kumkapı ve Kartal çiftleri günlük özette ayrıca raporlanıyor (canlı 24 sa MAE g/d, takaslı MAE, dedektör profili Δr).
  - Çiftin bir yönü yeniden eğitilmişse takas kararı dedektör profiline göre verilir; Kumkapı bu koşudan sonra bu durumda.

## Süre ve bellek (5.5)

- **Mac (dev):** toplam 42.2 s (duvar saati 43.6 s), tepe RSS ~400 MB.
  - Lokasyon başına değerlendirme ~2.3 s; terfi edenlerde son eğitimle 5–9 s.
  - Backfill ~3 s: eksik saat 58.743, kaynaklarda dolduracak gün yok, B2 kapalı.
- **Pi 5 tahmini:** birkaç kat yavaş, yani birkaç dakika.
  - Job zaman aşımı 3600 s, worker bellek sınırı 1536m.
  - Eğitim `asyncio.to_thread` ile çalışıyor, diğer job'ları (5 dk TKM toplama) bloklamaz.
- **Ölçüm notu:** worker içinde "tepe bellek" satırı process'in o ana kadarki en yüksek RSS'idir, yalnız eğitimin değil. Gerçek değerler Pi'deki ilk koşunun Telegram özetinde ("… dk, tepe bellek … MB").

## Açık soru — karar (2026-12-18)

Plan "hem mevcut modelden hem mevsimsel profilden daha iyi olmadan devreye girmez" diyordu ve Faz 5 kodu bunu uyguluyordu. Bu kuralla 4 lokasyonda canlıda kalan şampiyon, profilden de challenger'dan da kötüydü. Üç seçenek sunuldu:

1. Olduğu gibi bırak.
2. Şampiyon profilden kötüyse challenger yalnız şampiyondan ≥ %2 iyi olsun.
3. Üçünün en iyisi profilse canlı tahmini profil versin.

**Karar: seçenek 3.** Faz 5b'de uygulandı (plan "Faz 5b", rapor "Faz Raporları → Faz 5b"). Değişenler:
- Profil, sunulabilir bir model türü (`metrics.kind = profile`) oldu.
- Yeni aday challenger ile profilin iyisi; aralarındaki fark %2'den azsa profil. Yeni aday şampiyondan en az
  %2 iyiyse canlıya geçer. İlk haliyle kural kazananın profil dahil her adaydan %2 iyi olmasını istiyordu,
  bu PR #15 review'unda düzeltildi.
- TKM ile eğitilmiş şampiyon yalnız eğitimde görmediği saatlerde değerlendiriliyor.
- Günde 20'den az ölçülü saati olan günler eğitimden çıkarılıyor.

## Pi'deki ilk gerçek tur (2026-12-18, kullanıcının aktardığı)

- **Dry-run (`--no-backfill`):** 3 terfi dedi: KUMKAPI, CAGLAYAN_DONUS, FSM_AVRUPA.
- **Gerçek tur:** 2 terfi yaptı: CAGLAYAN %12.0, FSM_AVRUPA %20.9.
  - Dry-run listesindeki CAGLAYAN_DONUS ile gerçek turdaki CAGLAYAN aktarıldığı gibi yazıldı.
- **İki tur arasındaki fark:** gerçek turun backfill'i yerel kurtarma kopyalarından 2026-11-12 ve 11-13'ü bin deposuna ve ölçümlere ekledi. Bu günlerde yalnız 11–13 UTC vardı (günde 3 saat).
  - LightGBM `random_state=42` ile deterministik; iki tur arasındaki tek fark bu 6 saat.
  - KUMKAPI challenger'ı 3.2/3.4'ten 3.5/3.8'e geriledi ve 24 sa'te profilin (3.8/3.7) gerisinde kaldı.
  - 13 günlük eğitimle karar gürültü seviyesinde.
- **Faz 5b'nin bu farka çözümü:** günde < 20 ölçülü saatli günler eğitimden, `fit_state`'ten ve profilden tamamen çıkarılıyor. `tests/unit/test_retrain.py::test_partial_days_change_neither_decision_nor_scores` bu tür günler eklenince değerlendirmenin bire bir aynı kaldığını doğruluyor.
- **Yedek zamanı:** `backup_verified_at` turun başlangıcını yazıyordu: 11:35:24 yazıldı, oysa yükleme 11:36:11'de doğrulanmıştı. Faz 5b'den sonra doğrulamanın gerçek anı yazılıyor.

## Eski arşiv yapısı doğrulaması (2026-12-18, izinle tek saat)

- **Listeleme:** `b2s3:traffic-archive/segment_traffic/year=2026/month=04/day=27/` altında hour=00..23 klasörleri var. Her klasörde `manifest.json`, `segment_traffic_2026-04-27_HH.parquet` ve `.parquet.sha256` bulunuyor; düzen yeni günlerle aynı.
- **İndirme:** yalnız `hour=08/segment_traffic_2026-04-27_08.parquet` (2.863.452 bayt), salt okunur, scratchpad'e.
  - Şema bugünküyle aynı: `collected_at timestamp[us, UTC]`, `segment_id int32`, `data_date timestamp`, `speed_kmh float`, `congestion_class int16`, `data_type string`, `data_time string`.
  - 774.241 satır, 08:00:00 → 08:59:01, 13.852 segment.
- **Ingest:** `python -m src.segment_forecast.cli ingest --archive-root … --from 2026-04-27 --to 2026-04-27` 53.185 bin satırı üretti (4 bin, 13.841 segment).
  - `store-status` sonucu: "2026-04-27 1/24 53.185 EKSİK 00–07, 09–23" (yalnız bir saat indirildiği için beklenen).
- **Sonuç:** `ingest` / `ingest-b2` Nisan arşivini okuyor; Nisan–Temmuz bin deposunu üretmenin önünde yapı engeli yok. Başka indirme yapılmadı.
