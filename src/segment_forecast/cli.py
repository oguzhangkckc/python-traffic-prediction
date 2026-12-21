"""
Segment tahmini komut satırı aracı.

Örnekler:
  # 1) Arşivi 15 dk'lık özetlere çevir (yerel kopya varsa)
  python -m src.segment_forecast.cli ingest --archive-root /data/traffic-archive --from 2026-06-01 --to 2026-12-15

  # 1b) Yerel kopya yoksa: B2'den gün gün indir → özetle → sil (Raspberry Pi için disk dostu)
  python -m src.segment_forecast.cli ingest-b2 --from 2026-06-01 --to 2026-12-15

  # 2) Segment geometrisini DB'den dışa aktar (komşuluk grafı için)
  python -m src.segment_forecast.cli export-geometry --out data/segment_geometry.json

  # 3) Eğit + backtest raporu + artefakt (<models-dir>/<sürüm>/ + LATEST)
  python -m src.segment_forecast.cli train --geometry data/segment_geometry.json

  # 3b) Kopyalanan artefaktı doğrula (manifest: boyut + sha256) ve etkinleştir (LATEST'i atomik yazar)
  python -m src.segment_forecast.cli verify-artifact --version v20261221_1200
  python -m src.segment_forecast.cli activate --version v20261221_1200

  # 3c) Aylık trainer (prod'da compose trainer servisi) ve adayın şampiyonla karşılaştırılması
  python -m src.segment_forecast.cli trainer [--no-backup]
  python -m src.segment_forecast.cli evaluate-artifact --version v20270102_0130 [--promote]

  # 4) Depodaki son veriden çevrimdışı tahmin
  python -m src.segment_forecast.cli predict --out predictions.parquet

  # Bin deposunun durumu: gün başına saat/satır sayısı, eksik saatli günler işaretli
  python -m src.segment_forecast.cli store-status [--from 2026-11-14] [--to 2026-12-18] [--incomplete]

  # Deneme: sentetik arşiv üret
  python -m src.segment_forecast.cli synth --out /tmp/synth --days 63 --segments 500
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pandas as pd


def _settings():
    from config.settings import get_settings

    return get_settings()


def _date(s: str) -> date:
    return date.fromisoformat(s)


def cmd_synth(a) -> None:
    from src.segment_forecast.synthetic import generate_archive

    spec = generate_archive(a.out, _date(a.start), a.days, a.segments, a.snapshot_minutes, a.seed)
    print(f"{len(spec.seg_ids)} segment, {a.days} gün → {a.out}")


def cmd_ingest(a) -> None:
    from src.segment_forecast.ingest import ingest_local
    from src.segment_forecast.store import BinStore

    s = _settings().segment_forecast
    store = BinStore(a.store or s.bins_dir)
    end = _date(a.to) if a.to else (datetime.now(timezone.utc).date() - timedelta(days=1))
    stats = ingest_local(a.archive_root, store, _date(a.start), end, s.bin_minutes, a.overwrite,
                         a.threads or s.duckdb_threads, memory_limit=a.memory_limit or s.duckdb_memory_limit)
    print(json.dumps(stats, indent=2, default=str))


def cmd_ingest_b2(a) -> None:
    from src.segment_forecast.ingest import ingest_from_b2
    from src.segment_forecast.store import BinStore

    st = _settings()
    s = st.segment_forecast
    store = BinStore(a.store or s.bins_dir)
    end = _date(a.to) if a.to else (datetime.now(timezone.utc).date() - timedelta(days=1))
    stats = ingest_from_b2(st.archive, store, _date(a.start), end, a.tmp_dir, s.bin_minutes, a.overwrite,
                           a.threads or s.duckdb_threads, memory_limit=a.memory_limit or s.duckdb_memory_limit)
    print(json.dumps(stats, indent=2, default=str))


def store_status_lines(store, start: date, end: date, today: date, incomplete_only: bool = False) -> list[str]:
    from src.segment_forecast.store import hour_ranges

    lines = [f"{'gün':<12}{'saat':>7}{'satır':>12}  durum"]
    counts = {"tam": 0, "eksik": 0, "yok": 0}
    day = start
    while day <= end:
        hours = store.day_hours(day)
        if not hours:
            state, kind = "YOK" if not store.has_day(day) else "BOŞ", "yok"
        elif len(hours) == 24:
            state, kind = "", "tam"
        else:
            state, kind = "EKSİK " + hour_ranges(set(range(24)) - hours), "eksik"
        if day == today and state:
            state += " (bugün)"
        counts[kind] += 1
        if not (incomplete_only and kind == "tam"):
            rows = f"{store.day_rows(day):,}".replace(",", ".") if hours else "-"
            lines.append(f"{day.isoformat():<12}{(f'{len(hours)}/24' if hours else '-'):>7}{rows:>12}  {state}".rstrip())
        day += timedelta(days=1)
    total = sum(counts.values())
    lines.append(f"özet: {total} gün ({start} → {end}): {counts['tam']} tam, {counts['eksik']} eksik saatli, "
                 f"{counts['yok']} yok")
    return lines


def cmd_store_status(a) -> None:
    from src.segment_forecast.store import BinStore

    store = BinStore(a.store or _settings().segment_forecast.bins_dir)
    days = store.days()
    if not days and not (a.start and a.to):
        print(f"Depo boş: {store.root}")
        return
    start = _date(a.start) if a.start else days[0]
    end = _date(a.to) if a.to else days[-1]
    print("\n".join(store_status_lines(store, start, end, datetime.now(timezone.utc).date(), a.incomplete)))


def cmd_export_geometry(a) -> None:
    """segment_geometry tablosunu JSON'a yaz (senkron psycopg2)."""
    import psycopg2

    db = _settings().db
    conn = psycopg2.connect(host=db.host, port=db.port, dbname=db.name, user=db.user, password=db.password)
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT segment_id, coordinates, district FROM segment_geometry ORDER BY segment_id")
            rows = [{"segment_id": r[0], "coordinates": r[1], "district": r[2]} for r in cur.fetchall()]
    finally:
        conn.close()
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    Path(a.out).write_text(json.dumps(rows), encoding="utf-8")
    print(f"{len(rows)} segment geometrisi → {a.out}")


def cmd_train(a) -> None:
    from src.segment_forecast.model import TrainConfig, train
    from src.segment_forecast.store import BinStore
    from src.segment_forecast.weather import load_weather_file

    s = _settings().segment_forecast
    cfg = TrainConfig(
        bin_minutes=s.bin_minutes,
        horizons_min=[int(h) for h in (a.horizons or s.horizons_str).split(",")],
        test_days=a.test_days,
        val_days=a.val_days,
        max_train_rows=a.max_train_rows,
        learning_rate=a.learning_rate,
        num_leaves=a.num_leaves,
        refit=not a.no_refit,
        use_weather=bool(a.weather),
        num_threads=a.threads or 0,
        min_day_hours=a.min_day_hours,
        n_classes=a.n_classes,
    )
    weather_df = load_weather_file(a.weather) if a.weather else None
    store = BinStore(a.store or s.bins_dir)
    out_root = Path(a.models_dir or s.artifacts_dir)
    geometry = a.geometry or (s.geometry_path if Path(s.geometry_path).exists() else None)
    art, metrics = train(store, out_root, cfg, geometry, a.start, a.end, weather_df, a.version)
    print((out_root / art.version / "report.md").read_text(encoding="utf-8"))


async def _trainer_io(settings):
    from src.infrastructure.cache.redis_manager import get_redis
    from src.services.monitor_worker import build_alert_manager

    try:
        redis = await get_redis()
        await redis.ping()
    except Exception as exc:
        logging.getLogger(__name__).warning("Redis yok (%s): durum yalnız dosyaya yazılır", type(exc).__name__)
        redis = None
    return redis, build_alert_manager(redis, settings)


def cmd_trainer(a) -> None:
    import asyncio

    from src.infrastructure.cache.redis_manager import close_redis
    from src.segment_forecast.trainer import options_from_settings, run_trainer

    s = _settings()
    opts = options_from_settings(s.segment_forecast)
    for name in ("days", "max_train_rows", "threads", "min_mem_gib", "version"):
        if getattr(a, name) is not None:
            setattr(opts, name, getattr(a, name))
    opts.no_backup, opts.skip_mem_check, opts.once_per_month = a.no_backup, a.skip_mem_check, a.once_per_month

    async def main() -> dict:
        redis, alerts = await _trainer_io(s)
        try:
            return await run_trainer(s, opts, redis=redis, alerts=alerts)
        finally:
            await close_redis()

    state = asyncio.run(main())
    print(json.dumps(state, indent=2, ensure_ascii=False, default=str))
    sys.exit(1 if state["status"] == "hata" else 0)


def cmd_evaluate_artifact(a) -> None:
    import asyncio

    from src.segment_forecast.model import activate_version
    from src.segment_forecast.store import BinStore
    from src.segment_forecast.trainer import DECISION_PROMOTE, evaluate_artifact
    from src.services.segment_forecast_worker import active_version, backup_segment_artifact

    seg = _settings().segment_forecast
    root = Path(a.models_dir or seg.artifacts_dir)
    champion = a.champion or active_version(root)
    ev = evaluate_artifact(root, a.version, champion, BinStore(a.store or seg.bins_dir),
                           profile_window_days=seg.profile_window_days,
                           min_decision_days=seg.trainer_min_decision_days,
                           min_improvement=seg.trainer_min_improvement)
    print(json.dumps(ev.as_dict(), indent=2, ensure_ascii=False))
    if not a.promote or ev.decision != DECISION_PROMOTE:
        return
    problems = activate_version(root, a.version)
    if problems:
        sys.exit("Etkinleştirilmedi: " + "; ".join(problems))
    print(f"LATEST → {a.version}")
    if not a.no_backup:
        print(asyncio.run(backup_segment_artifact({}, a.version)))


def cmd_verify_artifact(a) -> None:
    from src.segment_forecast.model import verify_manifest

    root = Path(a.models_dir or _settings().segment_forecast.artifacts_dir)
    problems = verify_manifest(root / a.version)
    if problems:
        print("\n".join(problems))
        sys.exit(1)
    print(f"{root / a.version}: manifest doğrulandı")


def cmd_activate(a) -> None:
    from src.segment_forecast.model import activate_version

    root = Path(a.models_dir or _settings().segment_forecast.artifacts_dir)
    problems = activate_version(root, a.version)
    if problems:
        print("Etkinleştirilmedi:\n" + "\n".join(problems))
        sys.exit(1)
    print(f"LATEST → {a.version} ({root}); worker bir sonraki tahmin turunda yükler")


def cmd_predict(a) -> None:
    from src.segment_forecast.inference import SegmentForecaster
    from src.segment_forecast.store import BinStore, load_panel

    s = _settings().segment_forecast
    fc = SegmentForecaster.load(a.models_dir or s.artifacts_dir, a.version)
    store = BinStore(a.store or s.bins_dir)
    if a.origin:
        origin_end = pd.Timestamp(a.origin, tz="UTC") if pd.Timestamp(a.origin).tz is None else pd.Timestamp(a.origin)
    else:
        last = store.days()[-1]
        origin_end = pd.Timestamp(last, tz="UTC") + pd.Timedelta(days=1)
    start = origin_end - pd.Timedelta(minutes=fc.bin_minutes * fc.history_bins_needed())
    panel = load_panel(store, start, origin_end, fc.bin_minutes, seg_ids=fc.seg_ids)
    res = fc.predict(panel)
    df = res.to_frame()
    df.to_parquet(a.out, index=False) if a.out.endswith(".parquet") else df.to_csv(a.out, index=False)
    print(f"origin={res.origin_bin_start} · {len(res.seg_ids)} segment × {len(res.horizons_min)} ufuk → {a.out}")
    print(df.groupby("horizon_min")["congestion_class"].value_counts(normalize=True).unstack().round(3))


def main(argv: list[str] | None = None) -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    p = argparse.ArgumentParser(prog="segment_forecast", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)

    sp = sub.add_parser("synth", help="sentetik arşiv üret (test)")
    sp.add_argument("--out", required=True)
    sp.add_argument("--start", default="2026-09-21")
    sp.add_argument("--days", type=int, default=63)
    sp.add_argument("--segments", type=int, default=500)
    sp.add_argument("--snapshot-minutes", type=int, default=2)
    sp.add_argument("--seed", type=int, default=7)
    sp.set_defaults(fn=cmd_synth)

    sp = sub.add_parser("ingest", help="yerel arşiv kopyası → 15 dk bin deposu")
    sp.add_argument("--archive-root", required=True, help="içinde segment_traffic/ olan klasör")
    sp.add_argument("--from", dest="start", required=True)
    sp.add_argument("--to", default=None, help="dahil; varsayılan dün (UTC)")
    sp.add_argument("--store", default=None)
    sp.add_argument("--overwrite", action="store_true")
    sp.add_argument("--threads", type=int, default=None, help="DuckDB; varsayılan SEGFC_DUCKDB_THREADS")
    sp.add_argument("--memory-limit", default=None, help="DuckDB, örn. 1.5GB; varsayılan SEGFC_DUCKDB_MEMORY_LIMIT")
    sp.set_defaults(fn=cmd_ingest)

    sp = sub.add_parser("ingest-b2", help="B2'den gün gün indir → özetle → sil")
    sp.add_argument("--from", dest="start", required=True)
    sp.add_argument("--to", default=None)
    sp.add_argument("--store", default=None)
    sp.add_argument("--tmp-dir", default=None)
    sp.add_argument("--overwrite", action="store_true")
    sp.add_argument("--threads", type=int, default=None, help="DuckDB; varsayılan SEGFC_DUCKDB_THREADS")
    sp.add_argument("--memory-limit", default=None, help="DuckDB, örn. 1.5GB; varsayılan SEGFC_DUCKDB_MEMORY_LIMIT")
    sp.set_defaults(fn=cmd_ingest_b2)

    sp = sub.add_parser("store-status", help="bin deposu: gün başına saat/satır, eksik saatli günler")
    sp.add_argument("--store", default=None)
    sp.add_argument("--from", dest="start", default=None, help="varsayılan deponun ilk günü")
    sp.add_argument("--to", default=None, help="dahil; varsayılan deponun son günü")
    sp.add_argument("--incomplete", action="store_true", help="yalnız eksik saatli / olmayan günler")
    sp.set_defaults(fn=cmd_store_status)

    sp = sub.add_parser("export-geometry", help="segment_geometry tablosunu JSON'a yaz")
    sp.add_argument("--out", required=True)
    sp.set_defaults(fn=cmd_export_geometry)

    sp = sub.add_parser("train", help="eğit + backtest + artefakt")
    sp.add_argument("--store", default=None)
    sp.add_argument("--geometry", default=None)
    sp.add_argument("--models-dir", default=None)
    sp.add_argument("--from", dest="start", default=None)
    sp.add_argument("--to", dest="end", default=None, help="hariç (UTC zaman damgası)")
    sp.add_argument("--horizons", default=None, help="dk, virgüllü (varsayılan ayarlardan)")
    sp.add_argument("--test-days", type=int, default=7)
    sp.add_argument("--val-days", type=int, default=7)
    sp.add_argument("--max-train-rows", type=int, default=1_500_000)
    sp.add_argument("--learning-rate", type=float, default=0.05)
    sp.add_argument("--num-leaves", type=int, default=127)
    sp.add_argument("--weather", default=None, help="saatlik hava dosyası (time, rain_mm, snowfall_cm)")
    sp.add_argument("--threads", type=int, default=None)
    sp.add_argument("--no-refit", action="store_true")
    sp.add_argument("--min-day-hours", type=int, default=20,
                    help="depoda bundan az saati olan UTC günleri eğitim/profil/backtest dışı")
    sp.add_argument("--n-classes", type=int, choices=(4, 5), default=5,
                    help="hız→sınıf eşlemesinin sınıf sayısı (4: 3 eşikli eski artefakt düzeni)")
    sp.add_argument("--version", default=None)
    sp.set_defaults(fn=cmd_train)

    sp = sub.add_parser("trainer", help="aylık tur: eğit, şampiyonla karşılaştır, belirgin iyiyse etkinleştir + B2")
    sp.add_argument("--days", type=int, default=None, help="varsayılan SEGFC_TRAINER_DAYS")
    sp.add_argument("--max-train-rows", type=int, default=None, help="varsayılan SEGFC_TRAINER_MAX_TRAIN_ROWS")
    sp.add_argument("--threads", type=int, default=None, help="varsayılan SEGFC_TRAINER_THREADS")
    sp.add_argument("--min-mem-gib", type=float, default=None, help="varsayılan SEGFC_TRAINER_MIN_MEM_GIB")
    sp.add_argument("--version", default=None)
    sp.add_argument("--no-backup", action="store_true", help="terfide B2 yedeğini atla")
    sp.add_argument("--skip-mem-check", action="store_true")
    sp.add_argument("--once-per-month", action="store_true",
                    help="bu UTC ayında başarılı tur varsa hiçbir şey yapmadan çık (systemd timer)")
    sp.set_defaults(fn=cmd_trainer)

    sp = sub.add_parser("evaluate-artifact",
                        help="adayı (backtest_samples.parquet'li) aktif şampiyonla aynı örneklerde karşılaştır")
    sp.add_argument("--version", required=True, help="aday sürüm")
    sp.add_argument("--champion", default=None, help="varsayılan LATEST")
    sp.add_argument("--models-dir", default=None)
    sp.add_argument("--store", default=None)
    sp.add_argument("--promote", action="store_true", help="karar terfiyse etkinleştir + B2 yedeği")
    sp.add_argument("--no-backup", action="store_true")
    sp.set_defaults(fn=cmd_evaluate_artifact)

    for name, fn, text in (("verify-artifact", cmd_verify_artifact, "artefaktı manifest'e göre doğrula"),
                           ("activate", cmd_activate, "doğrula ve LATEST'i bu sürüme çevir")):
        sp = sub.add_parser(name, help=text)
        sp.add_argument("--version", required=True)
        sp.add_argument("--models-dir", default=None, help="varsayılan SEGFC_ARTIFACTS_DIR")
        sp.set_defaults(fn=fn)

    sp = sub.add_parser("predict", help="depodaki son veriden çevrimdışı tahmin")
    sp.add_argument("--store", default=None)
    sp.add_argument("--models-dir", default=None)
    sp.add_argument("--version", default=None)
    sp.add_argument("--origin", default=None, help="veri kesim anı (UTC); varsayılan deponun sonu")
    sp.add_argument("--out", default="segment_predictions.parquet")
    sp.set_defaults(fn=cmd_predict)

    a = p.parse_args(argv)
    a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
