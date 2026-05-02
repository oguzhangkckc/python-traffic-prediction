#!/usr/bin/env bash
# Full TimescaleDB backup — tüm tablolar dahil
# Cron: 0 3 * * * /home/oguzhan/projects/traffic-prediction/scripts/backup.sh >> /home/oguzhan/backups/backup.log 2>&1

set -euo pipefail

BACKUP_DIR="${BACKUP_DIR:-/home/oguzhan/backups/traffic-db}"
DB_CONTAINER="traffic_timescaledb"
DB_NAME="${DB_NAME:-istanbul_traffic}"
DB_USER="${DB_USER:-traffic_user}"
TIMESTAMP=$(date +"%Y-%m-%dT%H-%M-%S")
DOW=$(date +%u)  # 1=Pazartesi, 7=Pazar

# Pazar günleri weekly klasörüne, diğer günler daily klasörüne
if [ "${DOW}" -eq 7 ]; then
  TARGET_DIR="${BACKUP_DIR}/weekly"
  KEEP_COUNT=4
else
  TARGET_DIR="${BACKUP_DIR}/daily"
  KEEP_COUNT=7
fi

mkdir -p "${TARGET_DIR}"

BACKUP_FILE="${TARGET_DIR}/${TIMESTAMP}.sql.gz"

echo "[$(date -Iseconds)] Backup başlıyor → ${BACKUP_FILE}"

docker exec "${DB_CONTAINER}" \
  pg_dump -U "${DB_USER}" "${DB_NAME}" \
  --no-owner --no-acl \
  | gzip > "${BACKUP_FILE}"

SIZE=$(du -sh "${BACKUP_FILE}" | cut -f1)
echo "[$(date -Iseconds)] Tamamlandı: ${SIZE}"

# Google Drive'a upload et
rclone copy "${BACKUP_FILE}" gdrive:traffic-backups/
echo "[$(date -Iseconds)] Google Drive'a yüklendi"

# Eski backup'ları sil (en son KEEP_COUNT tanesini tut)
ls -t "${TARGET_DIR}"/*.sql.gz 2>/dev/null \
  | tail -n "+$((KEEP_COUNT + 1))" \
  | xargs -r rm --
echo "[$(date -Iseconds)] Rotasyon: ${TARGET_DIR} içinde en fazla ${KEEP_COUNT} backup tutuldu"
