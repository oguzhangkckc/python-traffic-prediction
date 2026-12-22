"""rclone komut tabanı, küçük yardımcılar ve hata sınıflandırması.

Arşiv yükleme (src/scripts/archive), içerik indirme (segment_forecast.ingest) ve B2 erişim
kontrolü aynı ağ bayraklarını buradan alır.
"""

from __future__ import annotations

import json
import re
import subprocess
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

# B2'nin native indirme host'ları (f00X.backblazeb2.com) Türkiye'de BTK tarafından engelli: TCP
# açılıyor, TLS kurulmuyor. rclone varsayılanları (60 sn contimeout, 10 low-level retry) tek bir
# çağrıyı dakikalarca asıyordu; bu bayraklar takılan bağlantıyı hızlıca düşürür.
NETWORK_FLAGS: tuple[str, ...] = (
    "--contimeout", "15s",
    "--timeout", "120s",
    "--low-level-retries", "3",
    "--retries", "3",
    # Aynı içerikli nesnede mtime güncellemek için rclone indirme host'una HEAD atıp takılıyordu.
    "--no-update-modtime",
)
DOWNLOAD_TIMEOUT_PER_DAY_SECONDS = 120
FILE_DOWNLOAD_TIMEOUT_SECONDS = 120
LISTING_CHECK_TIMEOUT_SECONDS = 30
EXIT_DIR_NOT_FOUND = 3
EXIT_FILE_NOT_FOUND = 4

QUOTA = "quota"
AUTH = "auth"
NETWORK = "network"
NOT_FOUND = "not_found"
OTHER = "other"
KIND_LABELS = {QUOTA: "kota", AUTH: "yetki", NETWORK: "ağ", NOT_FOUND: "nesne yok", OTHER: "diğer"}
QUOTA_MESSAGE = "B2 günlük kotası doldu (00:00 UTC'de sıfırlanır; Caps & Alerts)"
NATIVE_HOST_HINT = (
    "native indirme host'u (f00X) BTK engelli; upload remote'unda tek nesneye dokunan işlem kullanılmamalı"
)
_NATIVE_HOST = re.compile(r"(?i)backblazeb2\.com/file/|\bf\d{3}\.backblazeb2\.com")
# Python tarafındaki ağ istisnaları (httpx / requests / urllib3), modül import edilmeden sınıf adıyla tanınır.
_NETWORK_EXCEPTION_NAMES = frozenset({
    "ReadTimeout", "ConnectTimeout", "WriteTimeout", "PoolTimeout", "TimeoutException", "ReadTimeoutError",
    "ConnectTimeoutError", "ConnectError", "NewConnectionError", "SSLError",
})

# İstek kimlikleri (hex/base64) ve uploader'ın stats satırları ("401 B") durum kodu gibi görünebilir:
# kimlikler silinir, kodlar yalnız "StatusCode: 403" / "(401 …" / "HTTP 404" bağlamında aranır.
_IDS = re.compile(r"(?i)\b(?:request ?id|host ?id)\s*:\s*[^,\s]*")
_QUOTA = re.compile(r"(?i)cap[ _]exceeded")
_AUTH = re.compile(
    r"(?i)\bbad_auth_token\b|\bexpired_auth_token\b|\bunauthorized\b|InvalidAccessKeyId|SignatureDoesNotMatch|"
    r"(?:status ?code:?\s*|\(|HTTP\s)401\b"
)
# Gövdesiz 403 (S3 HeadObject: "api error Forbidden: Forbidden") kota da olabilir, yetki de: aynı turdaki
# listeleme sonucu olmadan karar verilmez. Mesajlı AccessDenied (kota metni yoksa) kota sayılmaz.
_FORBIDDEN = re.compile(r"(?i)(?:status ?code:?\s*|\(|HTTP\s)403\b|\bforbidden\b|AccessDenied")
_BODILESS_403 = re.compile(r"(?i)forbidden:\s*forbidden")
_NOT_FOUND = re.compile(
    r"(?i)NoSuchKey|NoSuchBucket|object not found|file not found|directory not found|\bnot_found\b|"
    r"(?:status ?code:?\s*|\(|HTTP\s)404\b"
)
_NETWORK = re.compile(
    r"(?i)i/o timeout|timed out|timeout|deadline exceeded|connection refused|connection reset|no such host|"
    r"network is unreachable|tls handshake|dial tcp|broken pipe|unexpected eof|zaman aşımı"
)


class RcloneError(RuntimeError):
    def __init__(self, message: str, returncode: int | None = None, output: str = "") -> None:
        super().__init__(message)
        self.returncode = returncode
        self.output = output


@dataclass(frozen=True)
class RemoteFile:
    path: str
    size: int
    sha1: str | None


def rclone_base(settings: Any, *flags: str) -> list[str]:
    """rclone + config + ağ bayrakları + flags + ARCHIVE_RCLONE_EXTRA_ARGS.

    Ek argümanlar en sonda: env'deki değer aynı bayrağın kod içi değerini ezebilsin.
    """
    cmd = [settings.rclone_bin]
    if settings.rclone_config:
        cmd += ["--config", settings.rclone_config]
    cmd += NETWORK_FLAGS
    cmd += flags
    cmd += list(getattr(settings, "rclone_extra_argv", ()) or ())
    return cmd


def download_remote(settings: Any) -> str:
    """İçerik indiren yolların remote'u: ARCHIVE_DOWNLOAD_REMOTE, boşsa ARCHIVE_B2_REMOTE."""
    return getattr(settings, "download_remote", "") or settings.b2_remote


def remote_type(settings: Any, remote: str, *, timeout: float = 15) -> str | None:
    """'ad:yol' remote'unun rclone backend tipi (b2, s3, …); bilinmiyorsa None. Bağlantı dizesi (':s3,…:yol') ise
    tip dizenin içinden okunur. listremotes --long yalnız ad ve tip yazar, config'teki sırları değil."""
    if remote.startswith(":"):
        return remote[1:].split(",", 1)[0].split(":", 1)[0] or None
    name = remote.split(":", 1)[0]
    if not name or ":" not in remote:
        return None
    cmd = [settings.rclone_bin] + (["--config", settings.rclone_config] if settings.rclone_config else [])
    try:
        proc = subprocess.run(cmd + ["listremotes", "--long"], capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0:
        return None
    for line in proc.stdout.splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[0] == f"{name}:":
            return parts[1]
    return None


def _tail(text: str, limit: int = 300) -> str:
    lines = [ln for ln in (text or "").strip().splitlines() if ln.strip()]
    return (lines[-1] if lines else "")[-limit:]


def _failure(text: str) -> str:
    return with_hint(_tail(text), text)


def _normalize_hashes(hashes: dict[str, str] | None) -> dict[str, str]:
    return {k.lower().replace("-", ""): v for k, v in (hashes or {}).items() if v}


def list_files(settings: Any, remote_dir: str, *, timeout: float = 120) -> dict[str, RemoteFile]:
    """remote_dir altındaki tüm dosyalar (göreli yol → RemoteFile), hash'ler listeleme API'sinden.

    Dizin yoksa boş sözlük; başka her hata RcloneError (yokluk ile hata ayrımı 'lost' kararı için şart).
    """
    cmd = rclone_base(settings) + ["lsjson", "-R", "--files-only", "--hash", "--no-mimetype", remote_dir]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        raise RcloneError(f"rclone lsjson zaman aşımı ({timeout:.0f} sn): {remote_dir}") from exc
    if proc.returncode == EXIT_DIR_NOT_FOUND:
        return {}
    if proc.returncode != 0:
        raise RcloneError(
            f"rclone lsjson başarısız (exit {proc.returncode}): {_failure(proc.stderr)}",
            proc.returncode, proc.stderr,
        )
    out: dict[str, RemoteFile] = {}
    for item in json.loads(proc.stdout or "[]"):
        if item.get("IsDir"):
            continue
        hashes = _normalize_hashes(item.get("Hashes"))
        out[item["Path"]] = RemoteFile(item["Path"], int(item.get("Size", -1)), hashes.get("sha1"))
    return out


def cat_file(settings: Any, remote_path: str, *, timeout: float = 30) -> bytes:
    """Küçük bir dosyanın içeriğini indirir (B2 erişim kontrolü, sidecar okuma)."""
    cmd = rclone_base(settings) + ["cat", remote_path]
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        raise RcloneError(f"rclone cat zaman aşımı ({timeout:.0f} sn): {remote_path}") from exc
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", "replace")
        raise RcloneError(f"rclone cat başarısız (exit {proc.returncode}): {_failure(err)}", proc.returncode, err)
    return proc.stdout


def list_paths(settings: Any, remote_dir: str, *, timeout: float = 60) -> list[str]:
    """remote_dir altındaki dosya yolları, hash'siz ve --fast-list'le (S3/B2'de 1000 nesne başına tek Class C
    çağrısı; klasör klasör gezmez). Dizin yoksa boş liste, başka hata RcloneError."""
    cmd = rclone_base(settings) + ["lsf", "-R", "--files-only", "--fast-list", remote_dir]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        raise RcloneError(f"rclone lsf zaman aşımı ({timeout:.0f} sn): {remote_dir}") from exc
    if proc.returncode == EXIT_DIR_NOT_FOUND:
        return []
    if proc.returncode != 0:
        raise RcloneError(
            f"rclone lsf başarısız (exit {proc.returncode}): {_failure(proc.stderr)}", proc.returncode, proc.stderr
        )
    return [ln.strip() for ln in proc.stdout.splitlines() if ln.strip()]


def list_top_dirs(settings: Any, remote: str, *, timeout: float = 30) -> list[str]:
    """Remote kökündeki klasörler (hafif listeleme: tek API çağrısı)."""
    cmd = rclone_base(settings) + ["lsf", "--dirs-only", "--max-depth", "1", remote]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        raise RcloneError(f"rclone lsf zaman aşımı ({timeout:.0f} sn): {remote}") from exc
    if proc.returncode != 0:
        raise RcloneError(
            f"rclone lsf başarısız (exit {proc.returncode}): {_failure(proc.stderr)}", proc.returncode, proc.stderr
        )
    return [ln.rstrip("/") for ln in proc.stdout.splitlines() if ln.strip()]


def classify_rclone_error(
    stderr: str | bytes | None, returncode: int | None, *, listing_ok: bool | None = None
) -> str:
    """rclone hatasının sınıfı: quota | auth | network | not_found | other.

    listing_ok: aynı turda aynı remote'ta listeleme başarılı mı (None = bilinmiyor). Yalnız gövdesiz
    403 / kodsuz AccessDenied için kullanılır: listeleme çalışıyorsa kota, o da reddediliyorsa yetki.
    Native indirme host'una giden ağ hatası ağ sınıfında kalır; mesajlara eklenen ipucu error_hint'ten.
    """
    text = stderr.decode("utf-8", "replace") if isinstance(stderr, bytes) else (stderr or "")
    text = _IDS.sub("", text)
    if _QUOTA.search(text):
        return QUOTA
    if _AUTH.search(text):
        return AUTH
    if _FORBIDDEN.search(text):
        if listing_ok is False:
            return AUTH
        if listing_ok is True and _BODILESS_403.search(text):
            return QUOTA
        return OTHER
    if returncode in (EXIT_DIR_NOT_FOUND, EXIT_FILE_NOT_FOUND) or _NOT_FOUND.search(text):
        return NOT_FOUND
    if _NETWORK.search(text):
        return NETWORK
    return OTHER


def error_hint(stderr: str | bytes | None, returncode: int | None = None) -> str | None:
    """Sınıfı değiştirmeyen ek açıklama: native indirme host'una (…backblazeb2.com/file/…) giden ağ hatası.

    rclone'un b2 backend'i tek nesneye dokunan işlemlerde (tek dosya kaynaklı copy, copyto, cat) nesneyi
    indirme host'una HEAD/GET ile sorar; klasör kopyası ve listeleme API host'unda kalır."""
    text = stderr.decode("utf-8", "replace") if isinstance(stderr, bytes) else (stderr or "")
    if _NATIVE_HOST.search(text) and classify_rclone_error(text, returncode) == NETWORK:
        return NATIVE_HOST_HINT
    return None


def with_hint(message: str, stderr: str | bytes | None, returncode: int | None = None) -> str:
    hint = error_hint(stderr, returncode)
    return f"{message} — {hint}" if hint else message


def needs_listing_check(stderr: str | bytes | None, returncode: int | None) -> bool:
    """Gövdesiz 403 ya da kota metni olmayan AccessDenied: kota mı yetki mi, listeleme sonucu söyler."""
    return (
        classify_rclone_error(stderr, returncode) == OTHER
        and classify_rclone_error(stderr, returncode, listing_ok=False) == AUTH
    )


def exception_output(exc: BaseException) -> tuple[str, int | None] | None:
    """Zincirdeki (ör. RuntimeError ← CalledProcessError) ilk rclone/subprocess hatasının çıktısı ve kodu."""
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, subprocess.TimeoutExpired):
            return "zaman aşımı", None
        if isinstance(current, RcloneError):
            return current.output or str(current), current.returncode
        if isinstance(current, subprocess.CalledProcessError):
            out = current.stderr or current.output or ""
            return (out.decode("utf-8", "replace") if isinstance(out, bytes) else out), current.returncode
        current = current.__cause__ or current.__context__
    return None


def is_network_exception(exc: BaseException) -> bool:
    """TimeoutError (ssl el sıkışma zaman aşımı dahil), bağlantı hataları ve httpx/requests/urllib3 zaman
    aşımları; zincirde ilk rclone/subprocess hatasına kadar bakılır (onun sınıfını çıktısı belirler)."""
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, (RcloneError, subprocess.SubprocessError)):
            return False
        if isinstance(current, (TimeoutError, ConnectionError)):
            return True
        if any(cls.__name__ in _NETWORK_EXCEPTION_NAMES for cls in type(current).__mro__):
            return True
        current = current.__cause__ or current.__context__
    return False


def classify_exception(exc: BaseException, *, listing_ok: bool | None = None) -> str:
    if getattr(exc, "kind", None) in KIND_LABELS:
        return exc.kind
    found = exception_output(exc)
    if found is None:
        if is_network_exception(exc):
            return NETWORK
        return classify_rclone_error(str(exc), None, listing_ok=listing_ok)
    kind = classify_rclone_error(found[0], found[1], listing_ok=listing_ok)
    # rclone hatası işlenirken Python tarafında zaman aşımı olduysa (en dıştaki istisna) sınıf ağdır
    return NETWORK if kind == OTHER and is_network_exception(exc) else kind


def exception_hint(exc: BaseException) -> str | None:
    """error_hint'in istisna hali: zincirdeki metinlerde native host (f00X) ve sınıf ağ ise BTK ipucu."""
    texts: list[str] = []
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        texts.append(f"{current} {getattr(current, 'output', '') or ''}")
        current = current.__cause__ or current.__context__
    if _NATIVE_HOST.search(" ".join(texts)) and classify_exception(exc) == NETWORK:
        return NATIVE_HOST_HINT
    return None


def listing_check(settings: Any, remote_path: str, *, timeout: float = LISTING_CHECK_TIMEOUT_SECONDS) -> str | None:
    """remote_path'te hafif listeleme (Class C). Başarılıysa None, değilse hatanın sınıfı.

    Klasörün olmaması listelemenin çalıştığını gösterir (başarılı sayılır).
    """
    cmd = rclone_base(settings) + ["lsf", "--max-depth", "1", remote_path]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return NETWORK
    if proc.returncode in (0, EXIT_DIR_NOT_FOUND):
        return None
    kind = classify_rclone_error(proc.stderr, proc.returncode)
    if kind == OTHER and needs_listing_check(proc.stderr, proc.returncode):
        return AUTH
    return kind


def classify_failure(settings: Any, exc: BaseException, listing_path: str) -> str:
    """İndirme hatasını sınıflar; gövdesiz 403'te aynı remote'ta listeleme yapıp kota/yetki ayırır."""
    found = exception_output(exc)
    if found is None or not needs_listing_check(*found):
        return classify_exception(exc)
    listing = listing_check(settings, listing_path)
    if listing is None:
        return classify_exception(exc, listing_ok=True)
    if listing == QUOTA:
        return QUOTA
    if listing == AUTH:
        return classify_exception(exc, listing_ok=False)
    return OTHER


def next_quota_reset(now: datetime) -> datetime:
    """B2 günlük kotaları 00:00 UTC'de sıfırlanır."""
    return (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)


def quota_resets_since(since: datetime, now: datetime) -> int:
    """since'ten sonra, now'a kadar (dahil) geçen 00:00 UTC sayısı."""
    return max(0, (now.date() - since.date()).days)


def copy_file(
    settings: Any, remote_path: str, dest: Path, *, timeout: float = FILE_DOWNLOAD_TIMEOUT_SECONDS
) -> Path:
    """Tek bir nesneyi dest'e indirir (copyto)."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    cmd = rclone_base(settings) + ["copyto", remote_path, str(dest)]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        raise RcloneError(f"rclone copyto zaman aşımı ({timeout:.0f} sn): {remote_path}") from exc
    if proc.returncode != 0:
        raise RcloneError(
            f"rclone copyto başarısız (exit {proc.returncode}): {_failure(proc.stderr)}", proc.returncode, proc.stderr
        )
    if not dest.exists():
        raise RcloneError(f"rclone copyto dosya üretmedi (nesne yok): {remote_path}", EXIT_FILE_NOT_FOUND)
    return dest


def copy_dir(settings: Any, remote_dir: str, dest_dir: Path, *, timeout: float) -> Path:
    """remote_dir'in içeriğini dest_dir'e indirir (copy)."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    cmd = rclone_base(settings) + ["copy", remote_dir, str(dest_dir)]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        raise RcloneError(f"rclone copy zaman aşımı ({timeout:.0f} sn): {remote_dir}") from exc
    if proc.returncode != 0:
        raise RcloneError(
            f"rclone copy başarısız (exit {proc.returncode}): {_failure(proc.stderr)}", proc.returncode, proc.stderr
        )
    return dest_dir
