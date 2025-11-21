import osmnx as ox
import pandas as pd
import networkx as nx

# İstanbul'u temsil eden bir coğrafi sınır tanımlayın.
place_name = "İstanbul, Türkiye"

print(f"'{place_name}' için yol ağı verisi OpenStreetMap'ten çekiliyor...")
try:
    # network_type="drive" kullanırken simplify=False eklemek daha tutarlı sonuçlar verebilir.
    G = ox.graph_from_place(place_name, network_type="drive", simplify=False)
except Exception as e:
    print(f"Hata: OSM verisi çekilemedi. Bağlantınızı veya yer adınızı kontrol edin: {e}")
    exit()

print("Veri çekildi. Segment özellikleri çıkarılıyor...")

# ----------------------------------------------------------------------
# Çıktı 1: Segment Özellikleri (Edges/Yollar)
# ----------------------------------------------------------------------
edges = ox.graph_to_gdfs(G, nodes=False, edges=True)

# Hata alınan nokta: 'u', 'v', 'key' değerlerini indeksten normal sütunlara taşı
edges = edges.reset_index()

# Segment ID'sini oluşturun (Artık 'u', 'v', 'key' sütun olarak mevcut)
edges['Segment_ID'] = edges.apply(
    # ID oluştururken NaN değerlerini kontrol etmek iyi olur, ancak OSMnx genellikle int döndürür.
    lambda row: f"{int(row['u'])}_{int(row['v'])}_{int(row['key'])}", axis=1
)

# İhtiyacımız olan temel mekansal ve yapısal özellikleri seçin.
# 'length' sütununu 'length_km'ye çevireceğimiz için onu da tutalım.
segment_features = edges[[
    'Segment_ID', 'length', 'highway', 'maxspeed', 'lanes', 'oneway'
]].copy()

# Uzunluğu km cinsine dönüştürme ve NaN değerlerini temizleme
segment_features['length_km'] = segment_features['length'] / 1000
segment_features['lanes'] = pd.to_numeric(segment_features['lanes'], errors='coerce').fillna(1).astype(
    int)  # Şerit sayısı yoksa 1 kabul et

# maxspeed sütununu temizleme (liste formatından çıkarıp, sayısal hale getirme)
segment_features['maxspeed'] = segment_features['maxspeed'].apply(
    lambda x: x[0] if isinstance(x, list) else x
)
segment_features['maxspeed'] = pd.to_numeric(
    segment_features['maxspeed'], errors='coerce'
).fillna(50).astype(int)  # Hız limiti yoksa 50 km/saat kabul et

# 'length' sütununu atma (artık 'length_km' var)
segment_features = segment_features.drop(columns=['length'])

# ----------------------------------------------------------------------
# Çıktı 2: Komşuluk Listesi (Adjacency List/Topoloji)
# ----------------------------------------------------------------------
adj_list = []

# Tüm segmentler üzerinde döngü yapın ve komşuluk ilişkisini çıkarın
# Şimdi u, v, key değerleri düğüm ve kenar verisi olarak kullanılabilir
for u, v, key, data in G.edges(keys=True, data=True):
    source_id = f"{u}_{v}_{key}"

    # İleri akış (u -> v) için komşuluk: v düğümünden çıkan diğer segmentleri bul.
    for _, neighbor_v, neighbor_key, neighbor_data in G.out_edges(v, keys=True, data=True):
        # Hedef segmentin ID'si (v -> neighbor_v)
        target_id = f"{v}_{neighbor_v}_{neighbor_key}"
        adj_list.append({
            'Source_Segment_ID': source_id,
            'Target_Segment_ID': target_id,
            'Connection_Type': 'Follows'  # Takip eden segment
        })

df_adj = pd.DataFrame(adj_list).drop_duplicates()

# ----------------------------------------------------------------------
# Verileri Kaydetme
# ----------------------------------------------------------------------

segment_features_path = 'segment_features_istanbul.csv'
adjacency_list_path = 'road_adjacency_list.csv'

segment_features.to_csv(segment_features_path, index=False)
df_adj.to_csv(adjacency_list_path, index=False)

print("\n--- İşlem Tamamlandı ---")
print(f"Segment Özellikleri '{segment_features_path}' dosyasına kaydedildi. ({len(segment_features)} segment)")
print(f"Komşuluk Listesi '{adjacency_list_path}' dosyasına kaydedildi. ({len(df_adj)} bağlantı)")

# İlk 5 satırı göster
print("\nSegment Özellikleri İlk 5 Satır:")
print(segment_features.head().to_markdown(index=False, numalign="left", stralign="left"))

print("\nKomşuluk Listesi İlk 5 Satır:")
print(df_adj.head().to_markdown(index=False, numalign="left", stralign="left"))