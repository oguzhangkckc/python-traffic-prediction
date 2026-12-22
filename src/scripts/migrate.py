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

DB koddan ileride olabilir (Faz 7.6): yeni imajın migration'ı koştuktan sonra önceki imaja geri dönülünce
alembic_version'daki revision bu imajın migration'ları arasında yoktur ve `upgrade head` "Can't locate revision"
ile düşer; api ve worker migrate'in başarısını beklediği için geri dönüş tam kesintiye dönüşürdü. Bu durumda şema
geri ALINMAZ (downgrade yok, stamp yok, self-heal yok): uyarı loglanır, exit 0. Yeni şema eski kodla uyumludur;
migration'lar yalnız ekleme yapar (docs/ops.md "Geri dönüş ve şema").

Çalıştırma:
  python -m src.scripts.migrate
"""

from __future__ import annotations

import logging
import sys

from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from alembic.util import CommandError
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


def _db_heads() -> tuple[str, ...]:
    engine = create_engine(get_settings().db.sync_url)
    try:
        with engine.connect() as conn:
            return tuple(MigrationContext.configure(conn).get_current_heads())
    finally:
        engine.dispose()


def _unknown_revisions(cfg: Config, heads: tuple[str, ...]) -> list[str]:
    # get_revision kısmi kimlikleri de eşler ("002" → 0020); tam küme karşılaştırılır
    known = {rev.revision for rev in ScriptDirectory.from_config(cfg).walk_revisions()}
    return sorted(h for h in heads if h not in known)


def _code_head(cfg: Config) -> str:
    return ", ".join(ScriptDirectory.from_config(cfg).get_heads())


def _warn_db_ahead(cfg: Config, revisions: list[str] | str) -> int:
    logger.warning(
        "DB şeması bu imajın kodundan ileride: DB'deki revision %s bu imajda yok (kodun son migration'ı %s). "
        "Önceki imaja geri dönülmüş olmalı; şema geri ALINMIYOR, migrate atlandı (exit 0). İleri sürüme "
        "dönülünce migrate normal çalışır. docs/ops.md \"Geri dönüş ve şema\"",
        revisions, _code_head(cfg),
    )
    return 0


def main() -> int:
    cfg = Config("alembic.ini")

    unknown = _unknown_revisions(cfg, _db_heads())
    if unknown:
        return _warn_db_ahead(cfg, unknown)

    try:
        command.upgrade(cfg, "head")
    except CommandError as exc:
        # Ön kontrol ile upgrade arasında başka bir migrate DB'yi ilerletmiş olabilir
        if "Can't locate revision" not in str(exc):
            raise
        return _warn_db_ahead(cfg, str(exc))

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
