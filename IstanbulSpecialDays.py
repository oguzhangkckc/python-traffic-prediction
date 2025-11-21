import pandas as pd
from datetime import timedelta
import holidays
import numpy as np
from datetime import datetime

# --- Ayarlar (Veri kapsamınız 2020-2026 olarak ayarlandı) ---
START_YEAR = 2020
END_YEAR = 2026
# Veri setinizin 2020 başından 2026 sonuna kadar saatlik kayıt içerdiğini varsayıyoruz
DATE_RANGE = pd.date_range(start=f'{START_YEAR}-01-01', end=f'{END_YEAR}-12-31', freq='H')

# --- 1. Temel Zaman Serisi Tablosunu Oluşturma ---
df_holidays = pd.DataFrame(DATE_RANGE, columns=['timestamp'])
df_holidays['timestamp'] = pd.to_datetime(df_holidays['timestamp'])
df_holidays['date'] = df_holidays['timestamp'].dt.normalize()

# --- 2. Resmi Tatilleri Çekme ve Kategorize Etme ---

tr_holidays = holidays.Turkey(years=range(START_YEAR, END_YEAR + 1))

# Tatil günlerini ve isimlerini DataFrame'e dönüştür (Hata Giderildi)
# date objesini Pandas datetime objesine çeviriyoruz
holiday_list = [{'date': pd.to_datetime(date), 'name': name} for date, name in tr_holidays.items()]
df_holiday_names = pd.DataFrame(holiday_list)
df_holiday_names['date'] = df_holiday_names['date'].dt.normalize()
df_holiday_names.drop_duplicates(subset=['date'], inplace=True)

# Kategorik setleri oluşturma
religious_dates = set()      # Dini Bayramlar (Kurban, Ramazan) - Kaçış trafiği
major_national_dates = set() # 29 Ekim, 19 Mayıs, 23 Nisan (Büyük Ulusal Tatiller) - Kutlama trafiği
minor_national_dates = set() # 1 Ocak, 1 Mayıs, 15 Temmuz (Diğer resmi tatiller)

for index, row in df_holiday_names.iterrows():
    date_dt = row['date']
    name = row['name']
    
    # 1. Dini Bayramlar (Religious Holidays)
    if any(keyword in name for keyword in ["Ramazan Bayramı", "Kurban Bayramı"]):
        religious_dates.add(date_dt)
        religious_dates.add(date_dt - timedelta(days=1)) # Arife gününü ekle
    
    # 2. Önemli Ulusal Tatiller (Major National Holidays)
    elif any(keyword in name for keyword in ["Cumhuriyet Bayramı", "Zafer Bayramı", "Gençlik", "Ulusal Egemenlik"]):
        major_national_dates.add(date_dt)
        if "Cumhuriyet Bayramı" in name:
             major_national_dates.add(date_dt - timedelta(days=1)) # 29 Ekim Arife
            
    # 3. Diğer Resmi Tatiller (Minor National Holidays)
    else:
        minor_national_dates.add(date_dt)

# --- 3. Yeni Kategorik Tatil Sütunlarını Ekleme (İngilizce İsimler) ---

df_holidays['is_religious_holiday'] = df_holidays['date'].isin(religious_dates).astype(int)
df_holidays['is_major_national_holiday'] = df_holidays['date'].isin(major_national_dates).astype(int)
df_holidays['is_minor_holiday'] = df_holidays['date'].isin(minor_national_dates).astype(int)

# --- Maç, Okul Tatili ve Hafta Sonu Şablonları (İngilizce İsimler) ---
df_holidays['is_school_break'] = 0
df_holidays['is_match_day'] = 0
df_holidays['match_stadium'] = 'None' 
df_holidays['is_weekend'] = df_holidays['timestamp'].dt.dayofweek.isin([5, 6]).astype(int)

# Yardımcı sütunu siliyoruz
df_holidays = df_holidays.drop(columns=['date'])

# --- Sonucu Kaydetme ---
output_file = 'special_days_categorized_final.csv'
df_holidays.to_csv(output_file, index=False)

print("\n--- Özel Günler Kategorizasyonu Tamamlandı ---")
print(f"Dosya '{output_file}' olarak kaydedildi. Bu dosyaya Maç ve Okul Tatili verileri eklenecek.")