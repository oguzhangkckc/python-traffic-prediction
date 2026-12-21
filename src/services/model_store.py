"""Lokasyon modeli sürümlerinin dosyaları.

Düzen (iki kökte aynı):
    <kök>/<model>/<model>_<KOD>_<sürüm><uzantı>            ör. lightgbm/lightgbm_KUMKAPI_2026.12.20.0200.lgbm.joblib
    <kök>/<model>/<model>_<KOD>_<sürüm>_features.joblib
<model> registry'deki aile adı (DEFAULT_MODEL). Mevsimsel profil sürümleri (Faz 5b, metrics.kind =
profile) aynı ailede durur, yalnız uzantı farklı: <model>_<KOD>_<sürüm>.profile.joblib. Böylece lokasyon
başına tek aktif satır kuralı (uq_model_registry_one_active) iki türü birlikte kapsar.
Kökler, aranma sırasıyla: MODELS_DIR (prod'da kalıcı volume, retrain buraya yazar) → imajdaki models_saved/
(2025 dedektör modelleri, sürüm 1.0.0). Yeni sürümlerin yanında sha256 eşleri (<dosya>.sha256) durur;
B2 yedeği <ARCHIVE_B2_REMOTE>/models/<KOD>/<sürüm>/.
"""

from __future__ import annotations

import asyncio
import logging
import re
import shutil
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

BUNDLED_DIR = Path(__file__).resolve().parents[2] / "models_saved"
DETECTOR_VERSION = "1.0.0"
SOURCE_DETECTOR = "detector-2025"
# İmajdaki 1.0.0 modellerinin eğitim verisinin sonu (2025-01-01 → 2025-11-30); registry sıralaması bununla
DETECTOR_TRAINED_AT = datetime(2025, 12, 1, tzinfo=timezone.utc)
SOURCE_TKM = "tkm_segment"
KIND_PROFILE = "profile"
FEATURES_SUFFIX = "_features.joblib"
SIDECAR_SUFFIX = ".sha256"

_EXTENSIONS = {
    "catboost": ".cbm",
    "lightgbm": ".lgbm.joblib",
    "xgboost": ".xgb.json",
    "random_forest": ".rf.joblib",
    "ensemble": "",
    KIND_PROFILE: ".profile.joblib",
}


@dataclass(frozen=True)
class ActiveModel:
    version: str
    source: str | None = None
    kind: str | None = None          # None: ailenin modeli (lightgbm); "profile": mevsimsel profil
    train_to: str | None = None      # TKM sürümlerinde eğitim verisinin (hariç) sonu, ISO

    @property
    def is_profile(self) -> bool:
        return self.kind == KIND_PROFILE


def extension(model_name: str) -> str:
    return _EXTENSIONS.get(model_name, ".joblib")


def artifact_name(model_name: str, code: str, version: str, kind: str | None = None) -> str:
    ext = extension(KIND_PROFILE) if kind == KIND_PROFILE else extension(model_name)
    return f"{model_name}_{code}_{version}{ext}"


def features_name(model_name: str, code: str, version: str) -> str:
    return f"{model_name}_{code}_{version}{FEATURES_SUFFIX}"


def relative_artifact(model_name: str, code: str, version: str, kind: str | None = None) -> str:
    return f"{model_name}/{artifact_name(model_name, code, version, kind)}"


def is_profile_artifact(path: Path) -> bool:
    return path.name.endswith(extension(KIND_PROFILE))


def model_roots(models_dir: str | Path) -> list[Path]:
    roots: list[Path] = []
    for root in (Path(models_dir), BUNDLED_DIR):
        if all(root.resolve() != r.resolve() for r in roots):
            roots.append(root)
    return roots


def version_of(file_name: str, model_name: str, code: str, kind: str | None = None) -> str | None:
    """`<model>_<KOD>_<sürüm><uzantı>` ise sürüm. Sürüm rakamla başlar: KUMKAPI, KUMKAPI_DONUS ile çakışmaz.
    kind verilmezse yalnız ailenin model dosyaları (en yeni dosyaya düşüş profil seçmez)."""
    base = Path(file_name).name
    ext = extension(KIND_PROFILE) if kind == KIND_PROFILE else extension(model_name)
    if base.endswith(FEATURES_SUFFIX) or base.endswith(SIDECAR_SUFFIX) or (ext and not base.endswith(ext)):
        return None
    stem = base[: len(base) - len(ext)] if ext else base
    m = re.match(rf"^{re.escape(model_name)}_{re.escape(code)}_(\d[\w.]*)$", stem)
    return m.group(1) if m else None


def version_key(version: str) -> tuple:
    return tuple((0, int(p), "") if p.isdigit() else (1, 0, p) for p in re.split(r"[._]", version))


def versions_in(root: Path, model_name: str, code: str) -> dict[str, Path]:
    found: dict[str, Path] = {}
    model_dir = root / model_name
    if not model_dir.is_dir():
        return found
    for path in model_dir.glob(f"{model_name}_{code}_*"):
        version = version_of(path.name, model_name, code)
        if version is not None:
            found[version] = path
    return found


def find_version(roots: list[Path], model_name: str, code: str, version: str, kind: str | None = None) -> Path | None:
    for root in roots:
        path = root / model_name / artifact_name(model_name, code, version, kind)
        if path.is_file():
            return path
    return None


def latest_artifact(roots: list[Path], model_name: str, code: str) -> Path | None:
    """Registry'de aktif satır yokken: ilk kökteki en yeni sürüm (prod'da boş volume → imajdaki 1.0.0)."""
    for root in roots:
        found = versions_in(root, model_name, code)
        if found:
            return found[max(found, key=version_key)]
    return None


def resolve_artifact(roots: list[Path], model_name: str, code: str, active: ActiveModel | None) -> Path | None:
    if active is not None:
        path = find_version(roots, model_name, code, active.version, active.kind)
        if path is not None:
            return path
        logger.error("[%s] registry'deki aktif sürüm %s dosyası yok (%s); en yeni dosyaya düşülüyor",
                     code, active.version, ", ".join(str(r) for r in roots))
    return latest_artifact(roots, model_name, code)


def features_path_for(artifact: Path, model_name: str) -> Path:
    ext = extension(KIND_PROFILE) if is_profile_artifact(artifact) else extension(model_name)
    stem = artifact.name[: len(artifact.name) - len(ext)] if ext and artifact.name.endswith(ext) else artifact.stem
    return artifact.with_name(stem + FEATURES_SUFFIX)


def new_version(now: datetime) -> str:
    return now.strftime("%Y.%m.%d.%H%M")


def save_version(model: Any, feature_engineer: Any, models_dir: str | Path, code: str, version: str,
                 family: str | None = None, kind: str | None = None) -> list[Path]:
    """Model + özellik durumu + iki sha256 eşi; dönüş: yazılan dört dosya. family: aile klasörü ve dosya
    önekinin adı (varsayılan model.name); kind=profile profil uzantısını seçer."""
    from src.scripts.archive.checksum import write_sha256_sidecar

    family = family or model.name
    model_dir = Path(models_dir) / family
    model_dir.mkdir(parents=True, exist_ok=True)
    artifact = model_dir / artifact_name(family, code, version, kind)
    features = model_dir / features_name(family, code, version)
    model.save(str(artifact))
    feature_engineer.save_state(str(features))
    return [artifact, features, write_sha256_sidecar(artifact), write_sha256_sidecar(features)]


def version_files(models_dir: str | Path, model_name: str, code: str, version: str) -> list[Path]:
    """Sürümün dosyaları, türünden bağımsız (model ya da profil artefaktı + özellik durumu + eşleri)."""
    model_dir = Path(models_dir) / model_name
    names = [artifact_name(model_name, code, version), artifact_name(model_name, code, version, KIND_PROFILE),
             features_name(model_name, code, version)]
    paths = [model_dir / n for n in names] + [model_dir / (n + SIDECAR_SUFFIX) for n in names]
    return [p for p in paths if p.is_file()]


def remove_version_files(models_dir: str | Path, model_name: str, code: str, version: str) -> int:
    """Yalnız kalıcı depodan siler; imajdaki models_saved/ hiçbir zaman silinmez."""
    if Path(models_dir).resolve() == BUNDLED_DIR.resolve():
        return 0
    files = version_files(models_dir, model_name, code, version)
    for path in files:
        path.unlink(missing_ok=True)
    return len(files)


def backup_remote_dir(remote: str, code: str, version: str) -> str:
    return f"{remote.rstrip('/')}/models/{code}/{version}"


async def backup_version(files: list[Path], remote_dir: str, archive_settings: Any,
                         staging_root: Path | None = None) -> list[str]:
    """Tek klasör kopyası + tek listeleme; boyut + SHA-1'i tutmayan dosya adları (boş = doğrulandı).

    Upload remote'unda tek nesneye dokunulmaz (BTK, docs/ops.md). Kota/yetki: uploader.B2RejectedError.
    staging_root: geçici kopyanın klasörü (büyük artefakt konteynerin küçük kök diski yerine volume'de)."""
    from src.infrastructure.rclone import list_files
    from src.scripts.archive.uploader import remote_matches_local, upload_dir

    if not files:
        raise FileNotFoundError(f"yedeklenecek dosya yok: {remote_dir}")
    with tempfile.TemporaryDirectory(prefix="model_backup_", dir=staging_root) as tmp:
        staging = Path(tmp)
        for path in files:
            shutil.copy2(path, staging / path.name)
        await upload_dir(staging, remote_dir, archive_settings)
        remote = await asyncio.to_thread(list_files, archive_settings, remote_dir)
        return sorted(p.name for p in staging.iterdir() if not remote_matches_local(remote.get(p.name), p))
