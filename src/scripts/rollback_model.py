"""Lokasyon modelini başka bir sürüme döndürür (model_registry.is_active). Çalışan worker/API bir sonraki
tahminde aktif sürümü yeniden çözer ve dosyası değiştiyse yükler; restart gerekmez. Sürüm bir LightGBM modeli
ya da mevsimsel profil (metrics.kind = profile) olabilir; ikisi aynı ailede, aynı şekilde geri alınır.

Kullanım (prod'da worker container'ında):
  python -m src.scripts.rollback_model --location KUMKAPI --list
  python -m src.scripts.rollback_model --location KUMKAPI              # aktiften bir önceki sürüm
  python -m src.scripts.rollback_model --location KUMKAPI --to 1.0.0   # belirli sürüm (dedektör modeli)
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from typing import Any


def choose_target(versions: list[Any], available: set[str], to: str | None) -> str:
    """versions: en yeni önce. Hedef: verilen sürüm ya da aktiften sonraki (daha eski) ilk dosyası olan sürüm."""
    known = [v.version for v in versions]
    active = next((v.version for v in versions if v.is_active), None)
    if to is not None:
        if to not in known:
            raise ValueError(f"registry'de yok: {to} (sürümler: {', '.join(known) or '-'})")
        if to not in available:
            raise ValueError(f"{to} dosyası MODELS_DIR'de ve imajda yok (B2 yedeğinden geri yükle: docs/ops.md)")
        if to == active:
            raise ValueError(f"{to} zaten aktif")
        return to
    older = known[known.index(active) + 1:] if active in known else known
    for version in older:
        if version in available:
            return version
    raise ValueError(f"aktif sürümden ({active or '-'}) eski, dosyası olan sürüm yok")


async def run(code: str, to: str | None, list_only: bool) -> int:
    from sqlalchemy import text

    from config.settings import get_settings
    from src.data.repositories.model_registry_repository import ModelRegistryRepository
    from src.infrastructure.database.connection import AsyncSessionLocal, engine
    from src.services.model_store import find_version, model_roots

    settings = get_settings()
    model_name = settings.prediction.default_model
    roots = model_roots(settings.app.models_dir)
    try:
        async with AsyncSessionLocal() as session:
            loc_id = await session.scalar(text("SELECT id FROM traffic_locations WHERE code = :c"), {"c": code})
            if loc_id is None:
                print(f"lokasyon yok: {code}", file=sys.stderr)
                return 2
            repo = ModelRegistryRepository(session, model_name)
            versions = await repo.versions(loc_id)
            available = {v.version for v in versions if find_version(roots, model_name, code, v.version, v.kind)}
            if list_only or not versions:
                print(f"{code} ({model_name}; kökler: {', '.join(str(r) for r in roots)})")
                for v in versions:
                    trained = f"{v.trained_at:%Y-%m-%d %H:%M} UTC" if v.trained_at else "-"
                    print(f"  {'*' if v.is_active else ' '} {v.version:<18} {v.kind or model_name:<9} "
                          f"{v.source or '-':<14} eğitim {trained}"
                          f" · dosya {'var' if v.version in available else 'YOK'}"
                          f" · B2 {'doğrulandı' if v.backup_verified_at else '-'}")
                if not versions:
                    print("  registry'de sürüm yok (ilk retrain imajdaki 1.0.0'ı kaydeder)")
                return 0
            try:
                target = choose_target(versions, available, to)
            except ValueError as exc:
                print(f"geri alınamadı: {exc}", file=sys.stderr)
                return 1
            old = next((v.version for v in versions if v.is_active), None)
            if not await repo.activate(loc_id, target):
                print(f"etkinleştirilemedi: {target}", file=sys.stderr)
                return 1
            await session.commit()
        kind = next((v.kind or model_name for v in versions if v.version == target), model_name)
        print(f"{code}: {old or '-'} → {target} ({kind}) aktif. Sonraki tahmin turunda (her saat :07) kullanılır.")
        return 0
    finally:
        await engine.dispose()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--location", required=True, help="lokasyon kodu, ör. KUMKAPI")
    parser.add_argument("--to", default=None, help="hedef sürüm (varsayılan: aktiften bir önceki)")
    parser.add_argument("--list", action="store_true", help="sürümleri listele, değiştirme")
    args = parser.parse_args()
    raise SystemExit(asyncio.run(run(args.location, args.to, args.list)))


if __name__ == "__main__":
    main()
