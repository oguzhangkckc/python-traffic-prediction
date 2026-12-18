"""model_registry: lokasyon modeli sürümleri (Faz 5). Lokasyon başına tek aktif sürüm (uq_model_registry_one_active).

horizon_hours bu tabloda lokasyon modelleri için NULL; UNIQUE(name, version, location_id, horizon_hours)
NULL'da çakışma saymadığından yazma ON CONFLICT yerine güncelle-yoksa-ekle ile yapılır.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from sqlalchemy import text

from src.services.model_store import KIND_PROFILE, SOURCE_TKM, ActiveModel, relative_artifact


@dataclass(frozen=True)
class RegistryVersion:
    version: str
    is_active: bool
    trained_at: datetime | None
    backup_verified_at: datetime | None = None
    metrics: dict[str, Any] = field(default_factory=dict)

    @property
    def source(self) -> str | None:
        return self.metrics.get("source")

    @property
    def kind(self) -> str | None:
        """None: ailenin modeli (Faz 5 sürümleri metrics.kind yazmaz); "profile": mevsimsel profil."""
        kind = self.metrics.get("kind")
        return KIND_PROFILE if kind == KIND_PROFILE else None

    @property
    def train_to(self) -> str | None:
        return self.metrics.get("train_to")

    def as_active(self) -> ActiveModel:
        return ActiveModel(self.version, self.source, self.kind, self.train_to)


_KEY = "name = :name AND location_id = :loc AND version = :version AND horizon_hours IS NULL"

_ACTIVE_SQL = text("""
    SELECT location_id, version, metrics FROM model_registry
    WHERE name = :name AND is_active AND horizon_hours IS NULL
""")
_VERSIONS_SQL = text("""
    SELECT version, is_active, trained_at, backup_verified_at, metrics FROM model_registry
    WHERE name = :name AND location_id = :loc AND horizon_hours IS NULL
    ORDER BY trained_at DESC NULLS LAST, id DESC
""")
_UPDATE_SQL = text(f"""
    UPDATE model_registry SET metrics = CAST(:metrics AS jsonb), artifact_path = :artifact,
           trained_at = COALESCE(CAST(:trained_at AS timestamptz), trained_at)
    WHERE {_KEY}
""")
_INSERT_SQL = text("""
    INSERT INTO model_registry (name, version, location_id, horizon_hours, metrics, artifact_path, is_active,
                                trained_at)
    VALUES (:name, :version, :loc, NULL, CAST(:metrics AS jsonb), :artifact, FALSE,
            COALESCE(CAST(:trained_at AS timestamptz), now()))
""")
_DEACTIVATE_SQL = text("""
    UPDATE model_registry SET is_active = FALSE
    WHERE name = :name AND location_id = :loc AND is_active AND version <> :version
""")
_ACTIVATE_SQL = text(f"UPDATE model_registry SET is_active = TRUE WHERE {_KEY}")
_DELETE_SQL = text(f"DELETE FROM model_registry WHERE {_KEY} AND NOT is_active")
_BACKUP_SQL = text(f"UPDATE model_registry SET backup_verified_at = :at WHERE {_KEY}")
_PENDING_SQL = text("""
    SELECT r.location_id, l.code, r.version FROM model_registry r
    JOIN traffic_locations l ON l.id = r.location_id
    WHERE r.name = :name AND r.horizon_hours IS NULL AND r.backup_verified_at IS NULL
      AND r.metrics->>'source' = :source
    ORDER BY r.trained_at
""")


def _finite(value: Any) -> Any:
    """jsonb NaN/Infinity kabul etmez: ölçülemeyen skor null yazılır."""
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, dict):
        return {k: _finite(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_finite(v) for v in value]
    return value


def _metrics(raw: Any) -> dict[str, Any]:
    if isinstance(raw, str):
        return json.loads(raw)
    return dict(raw or {})


class ModelRegistryRepository:
    def __init__(self, session: Any, model_name: str) -> None:
        self._session = session
        self._name = model_name

    async def active(self, location_id: int) -> ActiveModel | None:
        return (await self.active_by_location()).get(location_id)

    async def active_by_location(self) -> dict[int, ActiveModel]:
        rows = (await self._session.execute(_ACTIVE_SQL, {"name": self._name})).all()
        return {r.location_id: RegistryVersion(r.version, True, None, metrics=_metrics(r.metrics)).as_active()
                for r in rows}

    async def versions(self, location_id: int) -> list[RegistryVersion]:
        rows = (await self._session.execute(_VERSIONS_SQL, {"name": self._name, "loc": location_id})).all()
        return [RegistryVersion(r.version, bool(r.is_active), r.trained_at, r.backup_verified_at, _metrics(r.metrics))
                for r in rows]

    async def register(
        self, location_id: int, code: str, version: str, metrics: dict[str, Any], trained_at: datetime | None = None,
    ) -> None:
        """Sürümü pasif olarak kaydeder; varsa metrikleri günceller (aktifliğe dokunmaz)."""
        kind = KIND_PROFILE if metrics.get("kind") == KIND_PROFILE else None
        params = {
            "name": self._name, "loc": location_id, "version": version, "trained_at": trained_at,
            "metrics": json.dumps(_finite(metrics), default=str),
            "artifact": relative_artifact(self._name, code, version, kind),
        }
        result = await self._session.execute(_UPDATE_SQL, params)
        if not result.rowcount:
            await self._session.execute(_INSERT_SQL, params)

    async def activate(self, location_id: int, version: str) -> bool:
        """İki adım: önce diğerleri pasif, sonra bu sürüm aktif (tek aktif index'i satır satır denetlenir)."""
        params = {"name": self._name, "loc": location_id, "version": version}
        await self._session.execute(_DEACTIVATE_SQL, params)
        return bool((await self._session.execute(_ACTIVATE_SQL, params)).rowcount)

    async def delete(self, location_id: int, version: str) -> None:
        await self._session.execute(_DELETE_SQL, {"name": self._name, "loc": location_id, "version": version})

    async def mark_backup_verified(self, location_id: int, version: str, at: datetime) -> None:
        await self._session.execute(_BACKUP_SQL, {"name": self._name, "loc": location_id, "version": version, "at": at})

    async def pending_backups(self) -> list[tuple[int, str, str]]:
        """(location_id, kod, sürüm): TKM ile eğitilmiş, B2'de henüz doğrulanmamış sürümler."""
        rows = (await self._session.execute(_PENDING_SQL, {"name": self._name, "source": SOURCE_TKM})).all()
        return [(r.location_id, r.code, r.version) for r in rows]
