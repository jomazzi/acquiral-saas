#!/usr/bin/env bash
# Automated daily PostgreSQL backup script for Acquiral production (30-day rolling retention).
# Install on 129.121.95.173 via cron (root or postgres):
#   0 2 * * * /home/deploy/acquiral/scripts/daily_pg_backup.sh >> /home/deploy/backups/backup.log 2>&1
set -euo pipefail

BACKUP_DIR="${BACKUP_DIR:-/home/deploy/backups/daily}"
DB_NAME="${DB_NAME:-acquiraldb}"
RETENTION_DAYS="${RETENTION_DAYS:-30}"
TS="$(date +%Y%m%d_%H%M%S)"
OUT_FILE="${BACKUP_DIR}/${DB_NAME}_${TS}.dump"

mkdir -p "${BACKUP_DIR}"
chmod 700 "${BACKUP_DIR}"

sudo -u postgres pg_dump -Fc "${DB_NAME}" > "${OUT_FILE}"
chmod 600 "${OUT_FILE}"

# Verify archive integrity before pruning old backups
pg_restore --list "${OUT_FILE}" > /dev/null

# Remove backups older than RETENTION_DAYS
find "${BACKUP_DIR}" -name "${DB_NAME}_*.dump" -type f -mtime +"${RETENTION_DAYS}" -delete

echo "[$(date -Is)] Backup OK: ${OUT_FILE} ($(du -h "${OUT_FILE}" | cut -f1))"
