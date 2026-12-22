"""Production'da admin kimlik bilgisi kontrolü (Faz 7.4).

ADMIN_CREDENTIALS_ENFORCE=true iken (prod compose api ve worker'a verir) ADMIN_PASSWORD / ADMIN_JWT_SECRET bilinen
bir varsayılansa, boşsa ya da zayıfsa admin girişi ve token doğrulaması reddedilir (sitenin geri kalanı etkilenmez),
monitor critical alarm verir. Sorun metinleri değeri ya da uzunluğunu içermez: log'a, Redis'e, alarma girer.
APP_ENV'e bakılmaz: Pi'deki değeri bilinmiyor (.env.example'dan kopyalandıysa development) ve production logları
JSON'a çevirir.

Sonucu API yazar (REPORT_KEY): monitor worker'da çalışır, ama .env değişince yalnız api yeniden oluşturulabilir;
alarm api'nin gerçekte kullandığı değeri izlesin. Rapor yoksa (api kapalı) monitor kendi ortamını değerlendirir.
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any

MIN_PASSWORD_CHARS = 12
MIN_JWT_SECRET_BYTES = 32
# config/settings.py AdminSettings varsayılanları + .env.example'daki örnek değerler (testte eşitlenir)
KNOWN_DEFAULT_PASSWORDS = frozenset({"admin123", "change-me"})
KNOWN_DEFAULT_JWT_SECRETS = frozenset({"change-me-in-production-32bytes!!", "change-me"})

REPORT_KEY = "security:admin_credentials"
REPORT_TTL_SECONDS = 3 * 3600
OPS_DOC = 'docs/ops.md "Admin kimlik bilgileri"'


def credential_problems(password: str | None, jwt_secret: str | None, enforce: bool) -> list[str]:
    if not enforce:
        return []
    problems = []
    if not password or not password.strip():
        problems.append("ADMIN_PASSWORD boş")
    elif password in KNOWN_DEFAULT_PASSWORDS:
        problems.append("ADMIN_PASSWORD varsayılan değerde")
    elif len(password) < MIN_PASSWORD_CHARS:
        problems.append(f"ADMIN_PASSWORD {MIN_PASSWORD_CHARS} karakterden kısa")
    if not jwt_secret or not jwt_secret.strip():
        problems.append("ADMIN_JWT_SECRET boş")
    elif jwt_secret in KNOWN_DEFAULT_JWT_SECRETS:
        problems.append("ADMIN_JWT_SECRET varsayılan değerde")
    elif len(jwt_secret.encode("utf-8")) < MIN_JWT_SECRET_BYTES:
        problems.append(f"ADMIN_JWT_SECRET {MIN_JWT_SECRET_BYTES} bayttan kısa")
    return problems


def settings_problems(settings: Any) -> list[str]:
    return credential_problems(settings.admin.password, settings.admin.jwt_secret, settings.admin.credentials_enforce)


def disabled_detail(problems: list[str]) -> str:
    return (f"Admin girişi kapalı: {'; '.join(problems)}. Güçlü bir değer ayarlanıp api yeniden oluşturulana "
            f"kadar admin paneli kullanılamaz ({OPS_DOC}).")


async def write_report(redis: Any, problems: list[str], enforce: bool, now: datetime) -> None:
    payload = {"problems": problems, "enforce": enforce, "checked_at": now.isoformat()}
    await redis.set(REPORT_KEY, json.dumps(payload), ex=REPORT_TTL_SECONDS)


async def read_report(redis: Any) -> dict[str, Any] | None:
    raw = await redis.get(REPORT_KEY)
    return json.loads(raw) if raw else None
