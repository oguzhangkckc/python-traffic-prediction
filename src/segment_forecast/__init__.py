"""
Tüm TKM segmentleri için trafik yoğunluğu tahmini.

Akış:
    B2 arşivi (saatlik parquet, ham ~1 dk snapshot)
        → ingest.py      : 15 dakikalık segment özetleri (bins store, günlük parquet)
        → store.py       : yoğun (segment × zaman) panel matrisleri
        → profile.py     : segment serbest akış hızı, haftalık profil, sınıf eşikleri
        → graph.py       : geometriden komşuluk (downstream / upstream / yakın)
        → features.py    : origin anındaki bilgiyle (sızıntısız) özellik matrisi
        → model.py       : ufuk başına global LightGBM (direct multi-horizon)
        → evaluate.py    : persistence + profil baseline'larına karşı backtest
        → inference.py   : canlı tahmin (worker tarafından kullanılır)

CLI: python -m src.segment_forecast.cli --help
"""
