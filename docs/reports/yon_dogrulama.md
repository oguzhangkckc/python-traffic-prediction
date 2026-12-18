# Yön doğrulama raporu (salt okunur)

`python -m src.scripts.check_mapping_direction --store segment_bins --from 2026-11-14 --to 2026-12-16` çıktısı.

## Veri
- **Referans (2025):** `datasets_for_preprocessing/locations/<kod>.csv`, modellerin eğitildiği İBB dedektör verisi (2025-01-01 → 2025-11-30, saatlik). Gidiş dosyası dedektörün `GIDISHIZ`'i, dönüş dosyası `DONUSHIZ`'i (`src/scripts/preprocess_locations.py`; ham kaynak `datasets_for_preprocessing/01_fsm_veritalebi.csv`). Her çiftin iki dosyası aynı dedektörden.
- **Güncel:** bin deposu `segment_bins`, 2026-11-14 → 2026-12-16 (UTC günleri), DB'deki güncel eşlemeyle canlıdaki saatlik hesap (`hourly_from_bins`: 15 dk bin'de segment medyanlarının ortalaması, saatte ≥ 2 bin).
- **Profil:** hafta içi, tatil olmayan günler (`holiday_calendar.is_holiday`), Europe/Istanbul saatine göre 24 saatlik ortalama hız. Hız ≤ 0 atılır.
- **Ölçüler:** düz = ref gidiş↔güncel gidiş, ref dönüş↔güncel dönüş; takaslı = ref gidiş↔güncel dönüş, ref dönüş↔güncel gidiş. Pearson r şekli, MAE seviyeyi de ölçer (TKM–dedektör seviye farkı MAE'ye girer, r'ye girmez).
- **Karar (veriye bakmadan sabit):** Δr = ort. r(düz) − ort. r(takaslı), ΔMAE = ort. MAE(takaslı) − ort. MAE(düz). *uyumlu*: Δr ≥ 0.10 ve ΔMAE ≥ 0; *takas şüphesi*: Δr ≤ −0.10 ve ΔMAE ≤ 0; diğerleri *belirsiz*.

Kullanılan eşleme:

| Kod | segment_ids |
|---|---|
| FSM_AVRUPA | [472] |
| FSM_AVRUPA_DONUS | [10472] |
| D100_15TEMMUZ_AVRUPA | [442, 443] |
| D100_15TEMMUZ_AVRUPA_DONUS | [10443, 10442] |
| D100_KARTAL | [325] |
| D100_KARTAL_DONUS | [10325] |
| D100_KOZYATAGI | [314] |
| D100_KOZYATAGI_DONUS | [10314] |
| KUMKAPI | [2095] |
| KUMKAPI_DONUS | [12095] |
| CAGLAYAN | [1746] |
| CAGLAYAN_DONUS | [11746] |

## Saat kayması
Referansa 0 ve ±3 saat kayma uygulandı. Seçim takastan bağımsız: her çiftte düz ve takaslı atamadan iyi olanın ortalama r'si, çiftler üzerinden ortalandı; en yüksek olan seçildi (eşitlikte 0).

| Kayma (sa) | ort. en iyi r |
|---|---|
| +0 | 0.809 ← seçildi |
| -3 | 0.478 |
| +3 | 0.300 |

## Sonuç (kayma +0 sa)

| Çift | n gün (2025 g/d · güncel g/d) | düz r (g / d) | düz MAE | takaslı r | takaslı MAE | Δr | ΔMAE | karar |
|---|---|---|---|---|---|---|---|---|
| D100_15TEMMUZ_AVRUPA / D100_15TEMMUZ_AVRUPA_DONUS | 227/227 · 24/24 | 0.99 / 0.94 | 3.26 / 8.45 | 0.67 / 0.76 | 13.76 / 16.66 | +0.25 | +9.4 | **uyumlu** |
| D100_KARTAL / D100_KARTAL_DONUS | 227/227 · 24/24 | 0.88 / 0.77 | 5.35 / 20.04 | 0.65 / 0.87 | 11.24 / 13.42 | +0.06 | -0.4 | **belirsiz** |
| KUMKAPI / KUMKAPI_DONUS | 227/227 · 24/24 | 0.65 / -0.24 | 11.36 / 8.06 | -0.29 / -0.01 | 9.30 / 12.60 | +0.36 | +1.2 | **uyumlu** |
| CAGLAYAN / CAGLAYAN_DONUS | 227/227 · 24/24 | 0.88 / 0.98 | 12.55 / 7.07 | 0.49 / 0.70 | 14.09 / 12.02 | +0.34 | +3.2 | **uyumlu** |
| D100_KOZYATAGI / D100_KOZYATAGI_DONUS | 226/226 · 24/24 | 0.99 / 0.98 | 3.20 / 8.32 | 0.69 / 0.73 | 16.27 / 14.39 | +0.27 | +9.6 | **uyumlu** |
| FSM_AVRUPA / FSM_AVRUPA_DONUS | 227/227 · 24/24 | 0.97 / 0.91 | 7.54 / 18.79 | 0.45 / 0.80 | 20.51 / 19.50 | +0.32 | +6.8 | **uyumlu** |

Sağlamlık: referans yalnız 2025-09-15 → 2025-11-30 (güncel veriyle aynı mevsim, okul dönemi), aynı kayma:

| Çift | Δr | ΔMAE | karar |
|---|---|---|---|
| D100_15TEMMUZ_AVRUPA / D100_15TEMMUZ_AVRUPA_DONUS | +0.30 | +10.1 | uyumlu |
| D100_KARTAL / D100_KARTAL_DONUS | +0.06 | -0.2 | belirsiz |
| KUMKAPI / KUMKAPI_DONUS | +0.31 | +1.5 | uyumlu |
| CAGLAYAN / CAGLAYAN_DONUS | +0.36 | +3.5 | uyumlu |
| D100_KOZYATAGI / D100_KOZYATAGI_DONUS | +0.27 | +11.1 | uyumlu |
| FSM_AVRUPA / FSM_AVRUPA_DONUS | +0.28 | +6.8 | uyumlu |

## Öncelikli çiftlerin profilleri (hafta içi, km/s, kayma +0 sa)

### D100_15TEMMUZ_AVRUPA / D100_15TEMMUZ_AVRUPA_DONUS

| saat (TR) | 2025 gidiş | 2025 dönüş | güncel gidiş | güncel dönüş |
|---|---|---|---|---|
| 00 | 70 | 77 | 71 | 78 |
| 01 | 85 | 85 | 80 | 82 |
| 02 | 91 | 91 | 83 | 84 |
| 03 | 92 | 93 | 84 | 83 |
| 04 | 93 | 93 | 85 | 85 |
| 05 | 91 | 90 | 85 | 83 |
| 06 | 86 | 75 | 79 | 69 |
| 07 | 68 | 70 | 66 | 54 |
| 08 | 58 | 56 | 62 | 37 |
| 09 | 62 | 64 | 57 | 50 |
| 10 | 62 | 72 | 59 | 59 |
| 11 | 59 | 74 | 62 | 65 |
| 12 | 46 | 72 | 50 | 61 |
| 13 | 42 | 72 | 43 | 62 |
| 14 | 41 | 72 | 39 | 62 |
| 15 | 40 | 70 | 40 | 61 |
| 16 | 40 | 70 | 39 | 62 |
| 17 | 40 | 62 | 38 | 54 |
| 18 | 40 | 49 | 37 | 41 |
| 19 | 40 | 62 | 38 | 48 |
| 20 | 40 | 70 | 39 | 62 |
| 21 | 42 | 70 | 41 | 69 |
| 22 | 46 | 69 | 44 | 71 |
| 23 | 52 | 72 | 51 | 72 |

Genlik (maks − min, km/s): 2025 gidiş 53 · 2025 dönüş 44 · güncel gidiş 48 · güncel dönüş 48. Genliği < 10 km/s olan yönde r gürültüye dayanır.

### D100_KARTAL / D100_KARTAL_DONUS

| saat (TR) | 2025 gidiş | 2025 dönüş | güncel gidiş | güncel dönüş |
|---|---|---|---|---|
| 00 | 81 | 75 | 84 | 100 |
| 01 | 88 | 82 | 87 | 102 |
| 02 | 91 | 86 | 87 | 99 |
| 03 | 92 | 86 | 86 | 96 |
| 04 | 92 | 85 | 85 | 95 |
| 05 | 90 | 79 | 84 | 94 |
| 06 | 79 | 65 | 76 | 87 |
| 07 | 77 | 54 | 75 | 81 |
| 08 | 77 | 56 | 76 | 71 |
| 09 | 76 | 56 | 76 | 67 |
| 10 | 73 | 56 | 74 | 67 |
| 11 | 71 | 57 | 76 | 77 |
| 12 | 71 | 55 | 76 | 82 |
| 13 | 73 | 54 | 77 | 86 |
| 14 | 70 | 55 | 76 | 83 |
| 15 | 69 | 57 | 75 | 79 |
| 16 | 68 | 58 | 75 | 77 |
| 17 | 61 | 60 | 67 | 64 |
| 18 | 51 | 58 | 73 | 71 |
| 19 | 64 | 55 | 73 | 73 |
| 20 | 71 | 56 | 76 | 86 |
| 21 | 71 | 64 | 76 | 94 |
| 22 | 70 | 67 | 77 | 97 |
| 23 | 74 | 71 | 81 | 99 |

Genlik (maks − min, km/s): 2025 gidiş 41 · 2025 dönüş 32 · güncel gidiş 20 · güncel dönüş 37. Genliği < 10 km/s olan yönde r gürültüye dayanır.

### KUMKAPI / KUMKAPI_DONUS

| saat (TR) | 2025 gidiş | 2025 dönüş | güncel gidiş | güncel dönüş |
|---|---|---|---|---|
| 00 | 58 | 58 | 51 | 66 |
| 01 | 61 | 58 | 53 | 66 |
| 02 | 62 | 58 | 51 | 66 |
| 03 | 62 | 58 | 54 | 66 |
| 04 | 62 | 59 | 53 | 65 |
| 05 | 61 | 59 | 53 | 66 |
| 06 | 61 | 63 | 52 | 67 |
| 07 | 61 | 61 | 47 | 65 |
| 08 | 59 | 59 | 48 | 66 |
| 09 | 55 | 59 | 50 | 66 |
| 10 | 55 | 58 | 51 | 66 |
| 11 | 56 | 58 | 50 | 66 |
| 12 | 55 | 57 | 50 | 65 |
| 13 | 55 | 56 | 49 | 66 |
| 14 | 55 | 56 | 46 | 66 |
| 15 | 55 | 57 | 35 | 66 |
| 16 | 54 | 58 | 28 | 67 |
| 17 | 53 | 59 | 27 | 66 |
| 18 | 52 | 59 | 29 | 66 |
| 19 | 54 | 59 | 31 | 67 |
| 20 | 55 | 58 | 37 | 68 |
| 21 | 55 | 57 | 46 | 68 |
| 22 | 54 | 56 | 50 | 68 |
| 23 | 55 | 57 | 52 | 68 |

Genlik (maks − min, km/s): 2025 gidiş 10 · 2025 dönüş 7 · güncel gidiş 26 · güncel dönüş 3. Genliği < 10 km/s olan yönde r gürültüye dayanır.

## Yorum (elle yazıldı; betik yeniden koşarsa bu bölüm silinir)

**Sonuç: takas şüphesi yok.** Eşleme değiştirilmedi, migration yazılmadı, prod'a dokunulmadı. 2025 verisi altı çiftin hepsinde var (12 lokasyonun hepsi eşlemeli).

- **Saat kayması 0.** 2025 CSV'si zaten TR saatinde. ±3 saat kaydırınca ortalama r 0.81'den 0.48'e ve 0.30'a düşüyor. Seçim takastan bağımsız yapıldı.
- **D100_15TEMMUZ: uyumlu, büyük farkla** (Δr +0.25, ΔMAE +9.4; mevsim alt kümesinde +0.30 / +10.1).
  - Ayırt edici saatler sabah ya da akşam zirvesi değil, **12–16 TR öğleden sonra** aralığı:
    - 2025'te gidiş bu aralıkta ~40 km/s, dönüş ~70 km/s;
    - güncel eşlemede [442,443] 39–50 km/s, [10443,10442] ~61 km/s.
  - 18:00'de 2025'te iki yön de yavaş (40 / 49). Bu yüzden 2026-12-15 akşam tablosunun net olmaması beklenen bir durum; o saat yön ayırt etmiyor.
  - Sabah 08'de 2025'te dönüş tarafı düşüyor (56). Güncel dönüş de 08'de en düşük değerinde (37). Gözlediğiniz "sabah Anadolu→Avrupa akışı" ile aynı tablo.
- **Ad ve yön.** Modelin eğitildiği seri, 60 numaralı dedektörün ("D100 15 Temmuz Şehitler Köprüsü **Avrupa Girişi**") `GIDISHIZ`'i. Bu seri şekil ve seviye olarak 129°'lik [442,443]'le örtüşüyor (r 0.99, MAE 3.3 km/s).
  - Yani kodundaki AVRUPA, dedektörün **yerini** (köprünün Avrupa girişi) gösteriyor; gidiş = Avrupa→Anadolu.
  - Model ile canlı veri bu eşlemede tutarlı. Arayüzdeki etiketin "Anadolu yönü" diye değişmesi ayrı bir adlandırma kararı.
- **Kontrol: eski eşleme** (AVRUPA [10444], DÖNÜŞ [444]; 0019 öncesi). Aynı fonksiyonlarla aynı dönem için hesaplandı:
  - düz r 0.67 / 0.84, MAE 13.6 / 6.8;
  - takaslı r 0.96 / 0.82, MAE 13.6 / 19.8;
  - Δr −0.14 (r takası gösteriyor), ΔMAE +6.5, karar *belirsiz*.
  - Eski DÖNÜŞ segmenti 444, 2025 gidiş şeklini taşıyor (r 0.96). Yani 0019 öncesi eşleme şekil olarak terse yakındı. Yeni eşleme her ölçüde daha iyi; tek istisna dönüş MAE'si (8.45 – 6.8).
  - Kontrol, yöntemin terse kayan bir eşlemeyi r ile gördüğünü; tek başına MAE'nin seviye farkı yüzünden yanıltabildiğini gösteriyor. Karar kuralının ikisini birden istemesi bu yüzden.
- **D100_KARTAL: belirsiz, ama takas yönünde değil** (Δr +0.06, ΔMAE −0.4; mevsim alt kümesinde aynı).
  - Şekil düz atamayı destekliyor:
    - güncel gidiş [325] 17'de düşüyor (67); 2025 gidişin akşam düşüşü 17–18 (61 / 51);
    - güncel dönüş [10325] sabah 08–10'da düşüyor (67–71); 2025 dönüş 07–20 boyunca ~55.
  - Ama seviyeler farklı:
    - [10325] gece ~100 km/s, dedektör 75–86;
    - [325]'in genliği 20 km/s, dedektörün 41.
  - Bu, segmentlerin dedektörle aynı kesimi tam temsil etmediğine işaret ediyor (yön değil, yer). Haritada bakmanız önerilir.
- **KUMKAPI: "uyumlu" ama zayıf kanıt.**
  - 2025'te iki yön de neredeyse düz (genlik 10 / 7). Güncel dönüş [12095] de düz (3). Dönüş r'leri (−0.24, −0.01) gürültü.
  - Karar yalnız gidiş tarafına dayanıyor: [2095]'in 15–20 akşam düşüşü (27–37) 2025 gidişin hafif 16–18 düşüşüyle örtüşüyor (r 0.65; takaslı −0.01).
  - Yönden bağımsız bir bulgu: [2095] akşam 27 km/s'ye iniyor, dedektörün 2025'te en düşük değeri 52. 2025 dedektör serisiyle eğitilmiş model akşamları canlı veriden ~25 km/s yüksek tahmin eder.
- **CAGLAYAN, D100_KOZYATAGI, FSM_AVRUPA: açıkça uyumlu** (Δr +0.27…+0.34, ΔMAE > 0).

Kararı siz veriyorsunuz: rapor 15 Temmuz için yeni eşlemeyi destekliyor; Kartal ve Kumkapı için yön değil temsil (yer/seviye) sorusu açık.
