#!/usr/bin/env bash
# Restore from scripts/backup.sh output. DESTRUCTIVE: replaces the current database.
# Usage: scripts/restore.sh backups/storevision-db-<stamp>.dump [backups/storevision-data-<stamp>.tar.gz]
set -euo pipefail
DB="$1"; FILES="${2:-}"
sha256sum -c "$DB.sha256"
read -r -p "This will REPLACE the StoreVision database. Type RESTORE to continue: " ok
[[ "$ok" == "RESTORE" ]] || { echo "aborted"; exit 1; }
docker compose stop api worker beat web
docker compose exec -T db pg_restore -U storevision -d storevision --clean --if-exists --no-owner < "$DB"
if [[ -n "$FILES" ]]; then
  sha256sum -c "$FILES.sha256"
  docker compose run --rm --no-deps -v "$(cd "$(dirname "$FILES")" && pwd)":/backup --entrypoint sh api \
    -c "tar -xzf /backup/$(basename "$FILES") -C /data"
fi
docker compose start api worker beat web
echo "Restore complete. Verify with: curl -s localhost:3000/api/health"
