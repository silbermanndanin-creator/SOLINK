#!/usr/bin/env bash
# Backup database + application data (imports, evidence) from a Docker Compose deployment.
# Usage: scripts/backup.sh [backup_dir]
# Optional encryption: set BACKUP_GPG_RECIPIENT to encrypt archives with gpg before they leave the host.
set -euo pipefail
OUT="${1:-./backups}"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
mkdir -p "$OUT"
DB="$OUT/storevision-db-$STAMP.dump"
FILES="$OUT/storevision-data-$STAMP.tar.gz"
docker compose exec -T db pg_dump -U storevision -Fc storevision > "$DB"
docker compose run --rm --no-deps -v "$(cd "$OUT" && pwd)":/backup --entrypoint sh api \
  -c "tar -czf /backup/$(basename "$FILES") -C /data ."
for f in "$DB" "$FILES"; do
  sha256sum "$f" > "$f.sha256"
  if [[ -n "${BACKUP_GPG_RECIPIENT:-}" ]]; then
    gpg --batch --yes --encrypt --recipient "$BACKUP_GPG_RECIPIENT" "$f" && rm -f "$f"
  fi
done
echo "Backup written to $OUT ($STAMP). Store SV_CREDENTIAL_ENCRYPTION_KEY separately."
