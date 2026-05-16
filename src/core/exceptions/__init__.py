"""
Domain Exception'ları — SRP: her katman kendi exception'larını atar,
üst katmanlar catch edip uygun HTTP yanıtına çevirir.
"""

from __future__ import annotations


class TrafficPredictionError(Exception):
    """Uygulama base exception'ı."""
    pass


class LocationNotFoundError(TrafficPredictionError):
    """İstenen lokasyon bulunamadı."""

    def __init__(self, identifier: str) -> None:
        self.identifier = identifier
        super().__init__(f"Traffic location not found: '{identifier}'")


class ModelNotTrainedError(TrafficPredictionError):
    """Model henüz eğitilmemiş."""

    def __init__(self, model_name: str) -> None:
        self.model_name = model_name
        super().__init__(f"Model '{model_name}' is not trained. Run training pipeline first.")


class ModelNotFoundError(TrafficPredictionError):
    """Model dosyası bulunamadı."""

    def __init__(self, path: str) -> None:
        self.path = path
        super().__init__(f"Model file not found at: '{path}'")


class InsufficientDataError(TrafficPredictionError):
    """Tahmin için yeterli veri yok."""

    def __init__(self, required: int, available: int) -> None:
        super().__init__(
            f"Insufficient data for prediction. Required: {required} rows, available: {available}."
        )


class WeatherFetchError(TrafficPredictionError):
    """Hava durumu verisi çekilemedi."""

    def __init__(self, reason: str) -> None:
        super().__init__(f"Failed to fetch weather data: {reason}")


class DatabaseError(TrafficPredictionError):
    """Veritabanı işlem hatası."""
    pass


class PredictionHorizonError(TrafficPredictionError):
    """Geçersiz tahmin ufku."""

    def __init__(self, horizon: int) -> None:
        from src.core.entities.models import MAX_HORIZON_HOURS, MIN_HORIZON_HOURS
        super().__init__(
            f"Invalid horizon '{horizon}h'. Valid range: "
            f"{MIN_HORIZON_HOURS}-{MAX_HORIZON_HOURS}."
        )
