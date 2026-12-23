"""Deploy sonrası smoke test (Faz 7.6). Pi'nin kendi python3'üyle çalışır: yalnız standart kütüphane, src import etmez.

Geçme koşulu, süre dolmadan aynı denemede:
  /api/v1/health 200 ve data_age_seconds < --max-data-age (--skip-data-age ile aranmaz)
  --require-meta: /api/v1/segments/forecast/meta 200
Çıkış 0 = geçti, 1 = geçmedi. Son satır her zaman "SMOKE OK …" ya da "SMOKE FAIL …".
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.request

HEALTH_PATH = "/api/v1/health"
META_PATH = "/api/v1/segments/forecast/meta"


def fetch(url: str, timeout: float) -> tuple[int | None, bytes]:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, b""
    except (urllib.error.URLError, OSError, ValueError):
        return None, b""


def attempt(base: str, max_data_age: float, skip_data_age: bool, require_meta: bool,
            request_timeout: float) -> tuple[bool, str]:
    code, body = fetch(base + HEALTH_PATH, request_timeout)
    if code != 200:
        return False, f"health {code or 'bağlantı yok'}"
    age = None
    if not skip_data_age:
        try:
            age = json.loads(body or b"{}").get("data_age_seconds")
        except (ValueError, AttributeError):
            return False, "health yanıtı JSON değil"
        if age is None:
            return False, "health 200, data_age_seconds yok"
        if age >= max_data_age:
            return False, f"health 200, data_age_seconds {age:.0f} ≥ {max_data_age:.0f}"
    parts = ["health 200", "data_age atlandı" if skip_data_age else f"data_age {age:.0f} sn"]
    if require_meta:
        meta_code, _ = fetch(base + META_PATH, request_timeout)
        if meta_code != 200:
            return False, ", ".join(parts) + f", segment meta {meta_code or 'bağlantı yok'}"
        parts.append("segment meta 200")
    return True, ", ".join(parts)


def run(base: str, timeout: float, interval: float, max_data_age: float, skip_data_age: bool,
        require_meta: bool, request_timeout: float = 10.0, sleep=time.sleep, clock=time.monotonic) -> bool:
    deadline = clock() + timeout
    n = 0
    while True:
        n += 1
        ok, detail = attempt(base, max_data_age, skip_data_age, require_meta, request_timeout)
        if ok:
            print(f"SMOKE OK ({n}. deneme): {detail}", flush=True)
            return True
        if clock() + interval > deadline:
            print(f"SMOKE FAIL ({n} deneme, {timeout:.0f} sn): {detail}", flush=True)
            return False
        print(f"smoke {n}. deneme: {detail}; {interval:.0f} sn sonra yeniden", flush=True)
        sleep(interval)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--base", default="http://127.0.0.1:8001")
    p.add_argument("--timeout", type=float, default=300, help="toplam bekleme (sn); 0 = tek deneme")
    p.add_argument("--interval", type=float, default=10)
    p.add_argument("--max-data-age", type=float, default=600)
    p.add_argument("--skip-data-age", action="store_true")
    p.add_argument("--require-meta", action="store_true")
    a = p.parse_args(argv)
    ok = run(a.base.rstrip("/"), a.timeout, a.interval, a.max_data_age, a.skip_data_age, a.require_meta)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
