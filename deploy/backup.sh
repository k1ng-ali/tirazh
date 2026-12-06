#!/bin/sh
# Ежедневный бэкап БД: /backups/tirazh-YYYYmmdd-HHMM.sql.gz, старше BACKUP_KEEP_DAYS — удаляются.
# Восстановление:
#   gunzip -c backups/tirazh-....sql.gz | docker compose -f deploy/docker-compose.prod.yml \
#     --env-file .env exec -T db psql -U "$DB_USER" -d "$DB_NAME"
set -u
KEEP="${BACKUP_KEEP_DAYS:-14}"

while :; do
  file="/backups/tirazh-$(date -u +%Y%m%d-%H%M).sql.gz"
  if pg_dump --no-owner --clean --if-exists | gzip > "$file.tmp"; then
    mv "$file.tmp" "$file"
    echo "backup ok: $file ($(du -h "$file" | cut -f1))"
  else
    rm -f "$file.tmp"
    echo "backup FAILED" >&2
  fi
  find /backups -name 'tirazh-*.sql.gz' -mtime +"$KEEP" -delete
  sleep 86400
done
