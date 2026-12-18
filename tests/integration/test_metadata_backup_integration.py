"""Tablo yedeği ve geri yükleme tatbikatı gerçek dev DB ile (pytest -m integration).

Gereken: docker/docker-compose.dev.yml timescaledb (5433), migration'lar uygulanmış.
Tüm yazmalar tek bir transaction içinde yapılır ve test sonunda geri alınır.
"""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from config.settings import get_settings
from src.scripts.archive import metadata_backup as mb
from src.scripts.archive import restore_drill as drill

pytestmark = pytest.mark.integration

UTC = timezone.utc
DAY = date(2026, 12, 20)
T0 = datetime(2001, 1, 1, tzinfo=UTC)
METRICS = {"rmse": 8.02, "per_horizon": [{"h": 1, "mae": 4.1}, {"h": 24, "mae": 9.5}], "note": "İstanbul"}


@pytest.fixture
async def session_factory():
    engine = create_async_engine(get_settings().db.url)
    try:
        conn = await engine.connect()
    except Exception as exc:
        await engine.dispose()
        pytest.skip(f"Dev DB erişilemiyor: {type(exc).__name__}")
    trans = await conn.begin()
    if (await conn.scalar(text("SELECT to_regclass('calendar_overrides')"))) is None:
        await trans.rollback()
        await conn.close()
        await engine.dispose()
        pytest.skip("calendar_overrides yok — önce python -m src.scripts.migrate")
    factory = async_sessionmaker(
        bind=conn, class_=AsyncSession, expire_on_commit=False, join_transaction_mode="create_savepoint",
    )
    try:
        yield factory
    finally:
        await trans.rollback()
        await conn.close()
        await engine.dispose()


async def _scalar(factory, sql: str, **params):
    async with factory() as session:
        return await session.scalar(text(sql), params)


async def _seed(factory) -> int:
    async with factory() as session:
        loc_id = await session.scalar(text("SELECT min(id) FROM traffic_locations"))
        await session.execute(text(
            "INSERT INTO model_registry (name, version, location_id, horizon_hours, metrics, artifact_path, is_active) "
            "VALUES ('itest', '9.9.9', :loc, 1, CAST(:m AS jsonb), '/models/itest.pkl', false)"
        ), {"loc": loc_id, "m": json.dumps(METRICS)})
        await session.execute(text(
            "INSERT INTO calendar_overrides (date, kind, note) VALUES ('2001-01-02', 'holiday', 'itest')"
        ))
        await session.execute(text(
            "INSERT INTO traffic_measurements (time, location_id, average_speed, source) "
            "SELECT CAST(:t0 AS timestamptz) + make_interval(hours => g), :loc, 40 + g, 'tkm_segment' "
            "FROM generate_series(0, 5) g"
        ), {"t0": T0, "loc": loc_id})
        await session.execute(text(
            "INSERT INTO traffic_measurements (time, location_id, average_speed, source) "
            "VALUES (:t, :loc, 10, 'ibb_api')"
        ), {"t": T0 - timedelta(hours=1), "loc": loc_id})
        await session.execute(text(
            "UPDATE traffic_locations SET segment_ids = ARRAY[111, 222], segment_bearing = 90.5, "
            "mapping_updated_at = :t WHERE id = :loc"
        ), {"t": datetime(2026, 12, 19, 5, tzinfo=UTC), "loc": loc_id})
        await session.execute(text(
            "INSERT INTO archive_state (table_name, hour_bucket, status, sha256, row_count, retry_count) "
            "VALUES ('segment_traffic', :h0, 'cleaned', :sha, 1200, 0), ('segment_traffic', :h1, 'verified', :sha, 900, 2)"
        ), {"h0": T0, "h1": T0 + timedelta(hours=1), "sha": "a" * 64})
        await session.commit()
    return loc_id


async def test_backup_then_restore_roundtrip(session_factory, tmp_path):
    loc_id = await _seed(session_factory)
    staging = tmp_path / DAY.isoformat()
    report = await mb.build_backup(session_factory, get_settings().db, staging, DAY)
    assert [e for e in report.errors if not e.startswith("şema:")] == []  # pg_dump bu makinede olmayabilir
    for table in mb.TABLES:
        assert f"{table}.parquet" in report.files and (staging / f"{table}.parquet.sha256").exists()
    manifest, problems = mb.verify_local_backup(staging)
    assert problems == [] and manifest["alembic_version"]
    print("\nyedek boyutları:", json.dumps(report.as_dict()["rows"]),
          {name: info["size_bytes"] for name, info in report.files.items()})

    tm = pq.read_table(staging / "traffic_measurements.parquet")
    assert set(tm.column("source").to_pylist()) == {"tkm_segment"}
    mr = pq.read_table(staging / "model_registry.parquet").to_pylist()
    assert json.loads(next(r for r in mr if r["name"] == "itest")["metrics"]) == METRICS

    before = {t: await _scalar(session_factory, f"SELECT count(*) FROM ({sql}) s") for t, sql in mb.TABLES.items()}
    async with session_factory() as session:
        await session.execute(text("DELETE FROM model_registry WHERE name = 'itest'"))
        await session.execute(text("DELETE FROM calendar_overrides WHERE note = 'itest'"))
        await session.execute(text("DELETE FROM traffic_measurements WHERE time >= :t0 AND time < :t1"),
                              {"t0": T0, "t1": T0 + timedelta(hours=6)})
        await session.execute(text(
            "UPDATE traffic_locations SET segment_ids = NULL, segment_bearing = NULL, mapping_updated_at = NULL "
            "WHERE id = :loc"), {"loc": loc_id})
        await session.execute(text("DELETE FROM archive_state WHERE hour_bucket = :h"), {"h": T0})
        # Yedekten sonra değişen satır: geri yükleme ezmemeli.
        await session.execute(text("UPDATE archive_state SET status = 'failed' WHERE hour_bucket = :h"),
                              {"h": T0 + timedelta(hours=1)})
        await session.commit()

    _, dry, problems = await mb.run_restore(session_factory, staging, list(mb.TABLES), dry_run=True)
    assert problems == [] and all(r.error is None for r in dry)
    assert await _scalar(session_factory, "SELECT count(*) FROM model_registry WHERE name = 'itest'") == 0

    _, results, problems = await mb.run_restore(session_factory, staging, list(mb.TABLES), dry_run=False)
    assert problems == [] and [r.error for r in results] == [None] * len(mb.TABLES)
    by_table = {r.table: r for r in results}
    assert by_table["traffic_locations"].mappings_updated == 1
    for table, count in before.items():
        assert by_table[table].after == count, table

    assert await _scalar(session_factory, "SELECT metrics FROM model_registry WHERE name = 'itest'") == METRICS
    assert await _scalar(session_factory, "SELECT kind FROM calendar_overrides WHERE note = 'itest'") == "holiday"
    assert await _scalar(session_factory, "SELECT segment_ids FROM traffic_locations WHERE id = :loc",
                         loc=loc_id) == [111, 222]
    assert await _scalar(
        session_factory, "SELECT count(*) FROM traffic_measurements WHERE time >= :t0 AND time < :t1 "
        "AND source = 'tkm_segment'", t0=T0, t1=T0 + timedelta(hours=6)) == 6
    restored = await _scalar(session_factory, "SELECT status || ':' || row_count FROM archive_state "
                             "WHERE table_name = 'segment_traffic' AND hour_bucket = :h", h=T0)
    assert restored == "cleaned:1200"
    assert await _scalar(session_factory, "SELECT status FROM archive_state WHERE hour_bucket = :h",
                         h=T0 + timedelta(hours=1)) == "failed"
    max_id = await _scalar(session_factory, "SELECT max(id) FROM model_registry")
    assert await _scalar(session_factory, "SELECT last_value FROM model_registry_id_seq") >= max_id

    _, again, _ = await mb.run_restore(session_factory, staging, list(mb.TABLES), dry_run=False)
    assert all(r.after == r.before for r in again)  # ikinci kez: hiçbir şey eklenmez, eşleme güncellenmez
    assert all(r.mappings_updated == 0 for r in again)


async def test_restore_refuses_backup_with_conflicting_location_ids(session_factory, tmp_path):
    async with session_factory() as session:
        (a_id, a_code), (b_id, b_code) = (await session.execute(
            text("SELECT id, code FROM traffic_locations ORDER BY id LIMIT 2"))).all()
        path = tmp_path / "traffic_locations.parquet"
        pq.write_table(pa.table({"id": [b_id, a_id], "code": [a_code, b_code]}), path)
        problems = await mb.location_id_conflicts(session, path)
    assert set(problems) == {
        f"traffic_locations {a_code}: yedekte id {b_id}, DB'de {a_id}",
        f"traffic_locations {b_code}: yedekte id {a_id}, DB'de {b_id}",
    }

    staging = tmp_path / "staging"
    report = await mb.build_backup(session_factory, get_settings().db, staging, DAY)
    assert report.files
    pq.write_table(pa.table({"id": [b_id, a_id], "code": [a_code, b_code]}), staging / "traffic_locations.parquet")
    from src.scripts.archive.checksum import sha256_file, write_sha256_sidecar

    write_sha256_sidecar(staging / "traffic_locations.parquet")
    manifest = json.loads((staging / mb.MANIFEST).read_text())
    manifest["files"]["traffic_locations.parquet"].update(
        rows=2, sha256=sha256_file(staging / "traffic_locations.parquet"))
    (staging / mb.MANIFEST).write_text(json.dumps(manifest))
    _, results, problems = await mb.run_restore(session_factory, staging, list(mb.TABLES), dry_run=False)
    assert results == [] and problems[-1].startswith("location_id'ler yanlış lokasyona bağlanırdı")


async def test_restore_drill_candidates_come_from_archived_hours_with_sha(session_factory):
    rows = [
        (T0, "verified", "a" * 64, 10), (T0 + timedelta(hours=1), "cleaned", "b" * 64, None),
        (T0 + timedelta(hours=2), "failed", "c" * 64, 10), (T0 + timedelta(hours=3), "lost", None, 10),
        (T0 + timedelta(hours=4), "verified", None, 10),
    ]
    async with session_factory() as session:
        for hour, status, sha, count in rows:
            await session.execute(text(
                "INSERT INTO archive_state (table_name, hour_bucket, status, sha256, row_count) "
                "VALUES ('segment_traffic', :h, :s, :sha, :n)"
            ), {"h": hour, "s": status, "sha": sha, "n": count})
        await session.commit()
    async with session_factory() as session:
        found = [c for c in await drill.load_candidates(session) if c.hour.year == 2001]
        assert sorted((c.hour, c.status, c.row_count) for c in found) == [
            (T0, "verified", 10), (T0 + timedelta(hours=1), "cleaned", None),
        ]
        assert (await drill.load_hour(session, T0 + timedelta(hours=1))).status == "cleaned"
        assert await drill.load_hour(session, T0 + timedelta(hours=2)) is None
