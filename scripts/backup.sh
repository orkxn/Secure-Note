#!/usr/bin/env bash
# Backup of the database and uploaded files while the site keeps running.
#
#   scripts/backup.sh
#
# - The database is copied with SQLite's backup API (consistent even during writes).
# - Encrypted with `age` when BACKUP_AGE_RECIPIENT (a public key, age1...) is set, in the
#   environment or in .env. Strongly recommended: backups hold personal data.
# - Backups older than RETENTION_DAYS (from .env, default 60) are deleted, as the privacy
#   notice promises. Copies you moved elsewhere must be deleted there too.
#
# Daily at 03:30 with cron (crontab -e):
#   30 3 * * * /srv/secure-note/scripts/backup.sh >> $HOME/backups/backup.log 2>&1

set -euo pipefail
cd "$(dirname "$0")/.."

log() { printf '%s  %s\n' "$(date '+%F %T')" "$*"; }
die() { printf 'HATA: %s\n' "$*" >&2; exit 1; }
env_value() { grep -E "^$1=" .env 2>/dev/null | tail -n 1 | cut -d= -f2- | tr -d '"' || true; }

[ -f .env ] || die ".env bulunamadi."
command -v docker >/dev/null || die "docker bulunamadi."

BACKUP_DIR="${BACKUP_DIR:-$HOME/backups}"
RECIPIENT="${BACKUP_AGE_RECIPIENT:-$(env_value BACKUP_AGE_RECIPIENT)}"
KEEP_DAYS="${KEEP_DAYS:-$(env_value RETENTION_DAYS)}"
KEEP_DAYS="${KEEP_DAYS:-60}"
STAMP="$(date +%F-%H%M%S)"

umask 077  # backups are readable by the owner only
mkdir -p "$BACKUP_DIR"
[ -n "$(docker compose ps -q web)" ] || die "web konteyneri calismiyor."

if [ -n "$RECIPIENT" ]; then
    command -v age >/dev/null || die "BACKUP_AGE_RECIPIENT ayarli ama 'age' kurulu degil."
    SUFFIX=".age"
    protect() { age -r "$RECIPIENT"; }
else
    SUFFIX=""
    protect() { cat; }
    log "UYARI: yedek SIFRELENMEDEN yaziliyor. BACKUP_AGE_RECIPIENT ayarlayin (README, Yedekleme)."
fi

ARCHIVE="$BACKUP_DIR/storage-$STAMP.tar.gz$SUFFIX"
log "Yedek aliniyor: $ARCHIVE"
# Snapshot first, then the files: every document in the snapshot already has its files.
docker compose exec -T web sh -c '
    set -e
    rm -rf /app/storage/.snapshot
    python -m app.cli backup-db /app/storage/.snapshot/app.db >/dev/null
    status=0
    tar -czf - -C /app/storage originals masters -C /app/storage/.snapshot app.db || status=$?
    rm -rf /app/storage/.snapshot
    exit $status
' | protect > "$ARCHIVE.partial"
mv "$ARCHIVE.partial" "$ARCHIVE"

if [ -z "$SUFFIX" ]; then
    tar -tzf "$ARCHIVE" | grep -qx 'app.db' || die "Yedekte app.db yok: $ARCHIVE"
else
    [ -s "$ARCHIVE" ] || die "Yedek bos: $ARCHIVE"
fi
protect < .env > "$BACKUP_DIR/env-$STAMP.bak$SUFFIX"
log "Tamam: $ARCHIVE ($(du -h "$ARCHIVE" | cut -f1))"

# --- Retention ---------------------------------------------------------------------
find "$BACKUP_DIR" -maxdepth 1 -type f \
    \( -name 'storage-*.tar.gz*' -o -name 'env-*.bak*' \) -mtime +"$KEEP_DAYS" -print -delete \
    | sed 's/^/Silindi (saklama suresi doldu): /'
