#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Open-Meteo Historical API -> Hourly CSV (Istanbul example)
- Free & no API key.
- Chunks by month to avoid huge responses.
- Resume capable via progress file.
"""

import csv
import sys
import time
import json
import argparse
import requests
from datetime import date, datetime, timedelta

API_URL = "https://archive-api.open-meteo.com/v1/archive"

# Saatlik alanlar (ihtiyacına göre azalt/çoğalt)
HOURLY_VARS = [
    "temperature_2m",
    "apparent_temperature",
    "dewpoint_2m",
    "relative_humidity_2m",
    "pressure_msl",
    "precipitation",
    "rain",
    "snowfall",
    "cloud_cover",
    "shortwave_radiation",
    "direct_radiation",
    "diffuse_radiation",
    "wind_speed_10m",
    "wind_direction_10m",
    "wind_gusts_10m",
]

CSV_HEADER = ["time"] + HOURLY_VARS

def month_chunks(start: date, end: date):
    """Yield (chunk_start, chunk_end) for each month fully/partially overlapping range."""
    cur = date(start.year, start.month, 1)
    while cur <= end:
        # ay sonu
        nxt = (cur.replace(day=28) + timedelta(days=4)).replace(day=1)
        last_day = nxt - timedelta(days=1)
        c_start = cur if cur >= start else start
        c_end = last_day if last_day <= end else end
        yield c_start, c_end
        cur = nxt

def fetch_hourly(lat, lon, start_str, end_str, tz="Europe/Istanbul", retries=3, timeout=30):
    params = {
        "latitude": lat,
        "longitude": lon,
        "start_date": start_str,
        "end_date": end_str,
        "hourly": ",".join(HOURLY_VARS),
        "timezone": tz,
    }
    last_err = None
    for attempt in range(1, retries+1):
        try:
            r = requests.get(API_URL, params=params, timeout=timeout)
            if r.status_code == 200:
                return r.json()
            else:
                last_err = RuntimeError(f"HTTP {r.status_code}: {r.text[:160]}")
        except Exception as e:
            last_err = e
        sleep_for = min(5.0, attempt * 1.7)
        print(f"[{start_str}..{end_str}] attempt {attempt}/{retries} failed: {last_err} | retry in {sleep_for:.1f}s")
        time.sleep(sleep_for)
    raise last_err if last_err else RuntimeError("Unknown error")

def ensure_csv_header(path):
    try:
        with open(path, "x", newline="", encoding="utf-8") as f:
            csv.writer(f).writerow(CSV_HEADER)
    except FileExistsError:
        pass

def append_rows(path, rows):
    if not rows:
        return
    with open(path, "a", newline="", encoding="utf-8") as f:
        csv.writer(f).writerows(rows)

def load_progress(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}

def save_progress(path, obj):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, indent=2, ensure_ascii=False)

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--lat", type=float, required=True)
    ap.add_argument("--lon", type=float, required=True)
    ap.add_argument("--start", type=str, required=True)  # YYYY-MM-DD
    ap.add_argument("--end", type=str, required=True)    # YYYY-MM-DD
    ap.add_argument("--out", type=str, default="hourly.csv")
    ap.add_argument("--progress", type=str, default="progress_openmeteo.json")
    ap.add_argument("--delay", type=float, default=0.7)
    args = ap.parse_args()

    start = datetime.fromisoformat(args.start).date()
    end = datetime.fromisoformat(args.end).date()
    if start > end:
        print("START > END olamaz", file=sys.stderr)
        sys.exit(1)

    ensure_csv_header(args.out)
    prog = load_progress(args.progress)
    done = set(prog.get("done", []))

    chunks = list(month_chunks(start, end))
    total = len(chunks)
    processed = 0

    print(f"Koordinat: {args.lat},{args.lon}")
    print(f"Aralık   : {start} .. {end}  (ay parçası: {total})")
    print(f"Çıktı    : {args.out}")
    print(f"TZ       : Europe/Istanbul")
    print("--- Başlıyor ---")

    try:
        for c_start, c_end in chunks:
            key = f"{c_start}..{c_end}"
            if key in done:
                processed += 1
                continue

            data = fetch_hourly(args.lat, args.lon, c_start.isoformat(), c_end.isoformat())
            hours = data.get("hourly", {})
            times = hours.get("time") or []
            rows = []
            for i, t in enumerate(times):
                row = [t]
                for var in HOURLY_VARS:
                    arr = hours.get(var)
                    row.append("" if arr is None else arr[i])
                rows.append(row)

            append_rows(args.out, rows)
            done.add(key)
            processed += 1

            if processed % 3 == 0:  # ara sıra progress yaz
                save_progress(args.progress, {"done": sorted(done)})

            time.sleep(args.delay)

    finally:
        save_progress(args.progress, {"done": sorted(done)})
        print("--- Bitti ---")
        print(f"İşlenen ay-parçası: {processed}/{total}")
        print(f"CSV: {args.out}")

if __name__ == "__main__":
    main()
