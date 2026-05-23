"""
Prediction Service — Recursive multi-horizon trafik tahmini orchestre edici.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Callable

import pandas as pd

from src.core.entities.models import Prediction
from src.core.exceptions import ModelNotTrainedError
from src.core.interfaces import (
    IPredictionRepository,
    ITrafficModel,
    ITrafficRepository,
    IWeatherClient,
    IWeatherRepository,
)
from src.data.preprocessors.feature_engineer import TrafficFeatureEngineer
from src.data.preprocessors.holiday_calendar import is_holiday
from src.infrastructure.cache.redis_manager import CacheManager

logger = logging.getLogger(__name__)

MAX_SPEED = 120.0
HISTORY_HOURS = 168

# Her location_code için (model, feature_engineer) döndüren callable.
ModelLoader = Callable[[str], tuple[ITrafficModel, TrafficFeatureEngineer]]


class PredictionService:
    """
    Trafik tahmini is akisini yoneten orchestre edici servis (Facade).
    Tum bagimliliklar disaridan inject edilir (Dependency Injection).
    """

    def __init__(
        self,
        traffic_repo: ITrafficRepository,
        weather_repo: IWeatherRepository,
        prediction_repo: IPredictionRepository,
        weather_client: IWeatherClient,
        cache: CacheManager,
        model_loader: ModelLoader | None = None,
    ) -> None:
        self._traffic_repo = traffic_repo
        self._weather_repo = weather_repo
        self._prediction_repo = prediction_repo
        self._weather_client = weather_client
        self._cache = cache
        if model_loader is None:
            from src.services.model_loader import load_model_for_location
            model_loader = load_model_for_location
        self._load_model = model_loader

    async def generate_predictions_for_location(
        self, location_code: str, horizons: list[int]
    ) -> list[Prediction]:
        """
        Recursive multi-horizon tahminler uretir.
        Her adimda tahmin edilen deger, sonraki adimlarin lag feature'ina beslenir.
        """
        location = await self._traffic_repo.get_location_by_code(location_code)
        if not location or not location.id:
            raise ValueError(f"Location {location_code} not found.")

        try:
            model, feature_engineer = self._load_model(location_code)
        except FileNotFoundError as e:
            raise ModelNotTrainedError(location_code) from e

        # 1. Son 168 saatlik trafik verisini cek (lag feature'lar icin)
        from datetime import timezone as _tz
        now = datetime.now(_tz.utc).replace(microsecond=0)
        history_start = now - timedelta(hours=HISTORY_HOURS)
        measurements = await self._traffic_repo.get_measurements(
            location.id, history_start, now
        )

        if measurements:
            # Guncel gercek veri mevcut
            y_history = pd.Series(
                {m.time: m.average_speed for m in measurements if m.average_speed is not None},
                dtype=float,
            )
        else:
            # Gercek veri yok (eski DB) — predictions tablosundaki gap fill verisini lag icin kullan.
            # now degismez: tahminler hala bugundan uretilir.
            gap_preds = await self._prediction_repo.get_predictions_for_time_range(
                location.id, history_start, now
            )
            if gap_preds:
                y_history = pd.Series(
                    {p.target_time: p.predicted_speed for p in gap_preds if p.predicted_speed is not None},
                    dtype=float,
                )
                logger.info(f"Lag icin predictions tablosundan {len(gap_preds)} satir kullaniliyor.")
            else:
                # Son gercek veriye geri don
                latest = await self._traffic_repo.get_latest_measurement(location.id)
                if not latest or latest.time is None:
                    # Hic veri yok (yeni eklenmis lokasyon). Bos y_history ile devam et;
                    # feature_engineer lag/rolling icin seasonal_mean fallback'ini kullanir.
                    logger.warning(
                        f"{location_code}: hic gecmis veri yok, seasonal-mean fallback ile "
                        "tahmin uretiliyor."
                    )
                    y_history = pd.Series(dtype=float, index=pd.DatetimeIndex([], tz="UTC"))
                else:
                    fallback_end = latest.time
                    fallback_start = fallback_end - timedelta(hours=HISTORY_HOURS)
                    old_measurements = await self._traffic_repo.get_measurements(
                        location.id, fallback_start, fallback_end
                    )
                    if not old_measurements:
                        logger.warning(
                            f"{location_code}: en yakin gecmis veri bulunamadi, seasonal-mean "
                            "fallback ile tahmin uretiliyor."
                        )
                        y_history = pd.Series(dtype=float, index=pd.DatetimeIndex([], tz="UTC"))
                    else:
                        y_history = pd.Series(
                            {m.time: m.average_speed for m in old_measurements if m.average_speed is not None},
                            dtype=float,
                        )
                        logger.warning(
                            f"{location_code}: lag icin eski gercek veriye dusuluyor, "
                            "target_time yanlis olabilir."
                        )

        y_history = y_history.sort_index()
        current_time = now

        # 2. Ileri tarihli hava durumunu cek
        max_horizon = max(horizons)
        weather_forecasts: dict[datetime, dict] = {}
        try:
            forecasts = await self._weather_client.fetch_forecast(
                lat=location.lat, lon=location.lon, hours_ahead=max_horizon
            )
            for f in forecasts:
                f.location_id = location.id
                weather_forecasts[f.time] = {
                    "RAIN_MM": f.precipitation or 0.0,
                    "SNOWFALL_CM": f.snowfall or 0.0,
                }
            await self._weather_repo.save_weather_bulk(forecasts)
        except Exception as e:
            logger.warning(f"Hava durumu alinamadi, varsayilan degerler kullanilacak: {e}")

        # 3. Recursive multi-horizon forecasting
        y_rec = y_history.copy()
        predictions: list[Prediction] = []
        horizon_set = set(horizons)

        for step in range(1, max_horizon + 1):
            target_time = current_time + timedelta(hours=step)

            weather = weather_forecasts.get(target_time, {})
            holiday = is_holiday(target_time)

            X_row = feature_engineer.make_prediction_row(
                ts=target_time,
                y_history=y_rec,
                weather=weather,
                holiday=holiday,
            )

            try:
                speed_pred = model.predict(X_row)[0]
                speed_pred = max(0.0, speed_pred)
            except Exception as e:
                logger.error(f"Tahmin hatasi (step={step}, loc={location_code}): {e}")
                raise ModelNotTrainedError(location_code) from e

            # Recursive feedback
            y_rec[target_time] = speed_pred

            if step in horizon_set:
                density = max(0.0, min(1.0, 1.0 - speed_pred / MAX_SPEED))

                pred = Prediction(
                    target_time=target_time,
                    location_id=location.id,
                    horizon_hours=step,
                    predicted_speed=round(speed_pred, 2),
                    density_index=density,
                    confidence=0.85,
                    model_name=model.name,
                    model_version=model.version,
                    features_used=X_row.iloc[0].to_dict(),
                )
                predictions.append(pred)

        # 4. DB'ye kaydet
        await self._prediction_repo.save_predictions_bulk(predictions)

        # 5. Cache'i guncelle
        for pred in predictions:
            cache_key = self._cache.prediction_key(location_code, pred.horizon_hours)
            await self._cache.set(cache_key, {**pred.model_dump(), "location_code": location_code})

        logger.info(
            f"{len(predictions)} tahmin uretildi: {location_code} "
            f"(horizons={[p.horizon_hours for p in predictions]})"
        )
        return predictions
