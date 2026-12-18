"""
Prediction Service — Recursive multi-horizon trafik tahmini orchestre edici.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Awaitable, Callable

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
NORMAL_CONFIDENCE = 0.85
DEGRADED_CONFIDENCE = 0.3

if TYPE_CHECKING:
    from src.services.model_store import ActiveModel

# (location_code, registry'deki aktif sürüm ya da None) → (model, feature_engineer)
ModelLoader = Callable[[str, "ActiveModel | None"], tuple[ITrafficModel, TrafficFeatureEngineer]]
# location_id → registry'deki aktif sürüm (yoksa None: imajdaki / en yeni dosya)
ActiveModelLookup = Callable[[int], Awaitable["ActiveModel | None"]]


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
        max_data_age_hours: int | None = None,
        active_model: ActiveModelLookup | None = None,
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
        self._active_model = active_model
        if max_data_age_hours is None:
            from config.settings import get_settings
            max_data_age_hours = get_settings().prediction.max_data_age_hours
        self._max_data_age = timedelta(hours=max_data_age_hours)

    async def generate_predictions_for_location(
        self, location_code: str, horizons: list[int], now: datetime | None = None,
    ) -> list[Prediction]:
        """
        Recursive multi-horizon tahminler uretir. Lag kaynagi yalnizca traffic_measurements.

        Ufuk h'nin hedefi `simdiki saat basi + h`. Ozyineleme son gercek olcumun ertesi
        saatinden baslar; aradaki saatler ara adim olarak tahmin edilip lag'e beslenir.
        Son gercek olcum max_data_age_hours'tan eskiyse (ya da hic yoksa) tahmin yine
        uretilir: ozyineleme simdiki saatten baslar, eksik lag'ler seasonal_mean'e duser,
        confidence dusuk ve degraded=True.
        """
        location = await self._traffic_repo.get_location_by_code(location_code)
        if not location or not location.id:
            raise ValueError(f"Location {location_code} not found.")

        active = await self._active_model(location.id) if self._active_model is not None else None
        try:
            model, feature_engineer = self._load_model(location_code, active)
        except FileNotFoundError as e:
            raise ModelNotTrainedError(location_code) from e

        now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        current_hour = now.replace(minute=0, second=0, microsecond=0)
        measurements = await self._traffic_repo.get_measurements(
            location.id, current_hour - timedelta(hours=HISTORY_HOURS), now
        )
        y_history = pd.Series(
            {m.time: m.average_speed for m in measurements if m.average_speed is not None},
            dtype=float,
        )
        if y_history.empty:
            y_history = pd.Series(dtype=float, index=pd.DatetimeIndex([], tz="UTC"))
        y_history = y_history.sort_index()

        last_real = y_history.index.max() if len(y_history) else None
        data_age = (now - last_real.to_pydatetime()) if last_real is not None else None
        degraded = data_age is None or data_age > self._max_data_age
        if degraded:
            first_step = current_hour
            age_txt = "hic yok" if data_age is None else f"{data_age.total_seconds() / 3600:.1f} saat once"
            logger.warning(
                f"{location_code}: son gercek olcum {age_txt} — degraded tahmin "
                "(seasonal fallback, dusuk guven)."
            )
        else:
            first_step = last_real.to_pydatetime().replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
            logger.info(
                f"{location_code}: gerçek ölçüm kullanıldı — {len(y_history)} saat, "
                f"son {last_real.isoformat()}"
            )
        confidence = DEGRADED_CONFIDENCE if degraded else NORMAL_CONFIDENCE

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

        target_time = first_step
        last_target = current_hour + timedelta(hours=max_horizon)
        while target_time <= last_target:
            step = int((target_time - current_hour) / timedelta(hours=1))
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
            y_rec[pd.Timestamp(target_time)] = speed_pred

            if step in horizon_set:
                density = max(0.0, min(1.0, 1.0 - speed_pred / MAX_SPEED))

                pred = Prediction(
                    target_time=target_time,
                    location_id=location.id,
                    horizon_hours=step,
                    predicted_speed=round(speed_pred, 2),
                    density_index=density,
                    confidence=confidence,
                    model_name=model.name,
                    model_version=model.version,
                    features_used=X_row.iloc[0].to_dict(),
                    degraded=degraded,
                )
                predictions.append(pred)
            target_time += timedelta(hours=1)

        # 4. DB'ye kaydet
        await self._prediction_repo.save_predictions_bulk(predictions)

        # 5. Cache'i guncelle
        for pred in predictions:
            cache_key = self._cache.prediction_key(location_code, pred.horizon_hours)
            await self._cache.set(cache_key, {**pred.model_dump(), "location_code": location_code})

        logger.info(
            f"{len(predictions)} tahmin uretildi: {location_code} "
            f"(horizons={[p.horizon_hours for p in predictions]}, degraded={degraded})"
        )
        return predictions
