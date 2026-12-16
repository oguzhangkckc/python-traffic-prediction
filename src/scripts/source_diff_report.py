"""TKM saatlik ölçümleri (traffic_measurements, source='tkm_segment') ile her lokasyon modelinin
seasonal_mean'i (eğitim verisinin yerel saat × haftanın günü ortalaması) arasındaki fark.

Modeller İBB dedektör hızıyla, canlı lag'ler TKM segment hızıyla besleniyor; bu tablo iki kaynak
arasındaki sistematik seviye farkını gösterir (Faz 5 yeniden eğitim kararı için). Salt okunur.

Kullanım:
  python -m src.scripts.source_diff_report [--days 7]
"""

from __future__ import annotations

import argparse
import asyncio
from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd
from sqlalchemy import text

from src.data.preprocessors.feature_engineer import local_time
from src.services.location_measurements import SOURCE

_SQL = text("""
    SELECT l.code, l.segment_ids, m.time, m.average_speed
    FROM traffic_measurements m
    JOIN traffic_locations l ON l.id = m.location_id
    WHERE m.source = :source AND m.time >= :since AND m.average_speed IS NOT NULL
    ORDER BY l.code, m.time
""")


async def _load(days: int) -> pd.DataFrame:
    from src.infrastructure.database.connection import AsyncSessionLocal, engine

    since = datetime.now(timezone.utc) - timedelta(days=days)
    try:
        async with AsyncSessionLocal() as session:
            rows = (await session.execute(_SQL, {"source": SOURCE, "since": since})).all()
    finally:
        await engine.dispose()
    return pd.DataFrame(rows, columns=["code", "segment_ids", "time", "speed"])


def build_table(df: pd.DataFrame, seasonal_lookup) -> list[dict]:
    """seasonal_lookup(code) -> (seasonal_mean dict, global_mean)."""
    out = []
    for code, grp in df.groupby("code", sort=True):
        seasonal, global_mean = seasonal_lookup(code)
        ref = np.array([
            seasonal.get((local_time(t).hour, local_time(t).weekday()), global_mean) for t in grp["time"]
        ])
        tkm = grp["speed"].to_numpy(dtype=float)
        diff = tkm - ref
        out.append({
            "code": code,
            "segments": ",".join(str(s) for s in (grp["segment_ids"].iloc[0] or [])),
            "hours": len(grp),
            "tkm_mean": float(tkm.mean()),
            "seasonal_mean": float(ref.mean()),
            "mean_diff": float(diff.mean()),
            "mae": float(np.abs(diff).mean()),
            "corr": float(np.corrcoef(tkm, ref)[0, 1]) if len(grp) > 2 else float("nan"),
        })
    return out


def main() -> None:
    from src.services.model_loader import load_model_for_location

    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--days", type=int, default=7)
    args = parser.parse_args()

    df = asyncio.run(_load(args.days))
    if df.empty:
        print(f"Son {args.days} günde source='{SOURCE}' ölçüm yok.")
        return

    def lookup(code):
        fe = load_model_for_location(code)[1]
        return fe.seasonal_mean, fe.global_mean

    print(f"Son {args.days} gün — TKM saatlik ortalama vs model seasonal_mean (km/s; fark = TKM − seasonal)")
    print(f"{'lokasyon':<28} {'segment':>12} {'saat':>5} {'TKM ort':>8} {'seasonal':>9} {'ort fark':>9} {'MAE':>6} {'korel.':>7}")
    for r in build_table(df, lookup):
        print(f"{r['code']:<28} {r['segments']:>12} {r['hours']:>5} {r['tkm_mean']:8.1f} {r['seasonal_mean']:9.1f} "
              f"{r['mean_diff']:+9.1f} {r['mae']:6.1f} {r['corr']:7.2f}")


if __name__ == "__main__":
    main()
