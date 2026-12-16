"""Şema migration'larını çalıştırır — deploy'da tek seferlik `migrate` servisi bunu koşar.

Normalde `alembic upgrade head` yeter. Ancak DB sıfırlandığında (yeni sunucu, yeni
volume) şema init.sql'den gelir ve alembic_version tablosu ya hiç yoktur ya da
gerçeği yansıtmayan bir revision'da kalabilir — bu durumda `upgrade head` sessizce
"yapacak bir şey yok" der ve segment_geometry gibi tablolar eksik kalır.

Bu yüzden `upgrade head` sonrasında ORM metadata'sındaki tablolar DB'de var mı diye
bakılır; eksik varsa alembic_version `base`e çekilip tüm zincir yeniden koşulur.
Migration'ların hepsi idempotent olduğu için bu güvenlidir.

Kontrol upgrade'den ÖNCE yapılmaz: yeni tablo ekleyen, henüz koşmamış bir migration da
"eksik tablo" gibi görünür ve her böyle deploy'da tüm zincir gereksiz yere (0005'in büyük
segment_traffic index'ini yeniden kurması dahil) baştan koşardı.

Çalıştırma:
  python -m src.scripts.migrate
"""

from __future__ import annotations

import logging
import sys

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect

from config.settings import get_settings
from src.infrastructure.database.connection import Base
from src.infrastructure.database import models  # noqa: F401  — tabloları metadata'ya kaydeder

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger(__name__)
# alembic.ini'nin fileConfig'i root logger'ı WARN'a çekiyor; bu script'in çıktısı
# deploy loglarında görünsün diye kendi seviyesini sabitliyoruz.
logger.setLevel(logging.INFO)


def _missing_tables() -> list[str]:
    engine = create_engine(get_settings().db.sync_url)
    try:
        existing = set(inspect(engine).get_table_names())
    finally:
        engine.dispose()
    return sorted(set(Base.metadata.tables) - existing)


def main() -> int:
    cfg = Config("alembic.ini")

    command.upgrade(cfg, "head")

    missing = _missing_tables()
    if missing:
        logger.warning(
            "upgrade head sonrası şemada eksik tablo(lar) var: %s — alembic geçmişi "
            "'base'e alınıp tüm migration'lar yeniden koşuluyor",
            ", ".join(missing),
        )
        command.stamp(cfg, "base", purge=True)
        command.upgrade(cfg, "head")

    still_missing = _missing_tables()
    if still_missing:
        logger.error("Migration sonrası hâlâ eksik tablo var: %s", ", ".join(still_missing))
        return 1

    logger.info("Şema güncel.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
