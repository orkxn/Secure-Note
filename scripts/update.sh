#!/usr/bin/env bash
# Safe update of a running installation: back up, pull, rebuild, verify.
#
# Usage (on the server, from anywhere):
#   /path/to/secure-note/scripts/update.sh
#
# It never deletes data and never runs "docker compose down -v".
# The site stays up during the backup and the build; it is down only for the restart.
# If the new version fails, it stops and prints the rollback command; it does not roll back by itself.

set -euo pipefail

cd "$(dirname "$0")/.."

HEALTH_URL="http://127.0.0.1:8000/healthz"

log() { printf '\n==> %s\n' "$*"; }
die() { printf '\nHATA: %s\n' "$*" >&2; exit 1; }

# --- Preconditions -------------------------------------------------------------

[ -f .env ] || die ".env bulunamadi. Sunucudaki .env dosyasi olmadan guncelleme yapilmaz."
command -v docker >/dev/null || die "docker bulunamadi."
command -v git >/dev/null || die "git bulunamadi."

if [ -n "$(git status --porcelain)" ]; then
    git status --short
    die "Sunucudaki kodda yerel degisiklik var. Once bunlari inceleyin (git stash veya commit)."
fi

OLD_COMMIT="$(git rev-parse --short HEAD)"
[ -n "$(docker compose ps -q web || true)" ] || die "web konteyneri bulunamadi. Once 'docker compose up -d' ile baslatin."

# --- 1. Backup (the site keeps running) ---------------------------------------------

log "Yedek aliniyor (commit: $OLD_COMMIT)"
./scripts/backup.sh

# --- 2. Update -------------------------------------------------------------------

log "Kod guncelleniyor"
git pull --ff-only
NEW_COMMIT="$(git rev-parse --short HEAD)"

log "Yeni imaj derleniyor (eski surum calismaya devam ediyor)"
if ! docker compose build; then
    git checkout -q "$OLD_COMMIT"
    die "Derleme basarisiz. Kod $OLD_COMMIT surumune geri alindi; calisan site degismedi."
fi

log "Yeniden baslatiliyor"
docker compose up -d

# --- 3. Verify -------------------------------------------------------------------

log "Saglik kontrolu (en fazla 2 dakika)"
for _ in $(seq 1 40); do
    if curl -sf -m 5 "$HEALTH_URL" >/dev/null 2>&1; then
        echo "Uygulama yanit veriyor."
        log "Guncelleme tamamlandi: $OLD_COMMIT -> $NEW_COMMIT"
        echo "Simdi bir giris yapip bir notu indirerek kontrol edin."
        exit 0
    fi
    sleep 3
done

docker compose logs --tail 60 web converter
cat >&2 <<MSG

HATA: Uygulama 2 dakika icinde yanit vermedi.
Loglarin tamami yukarida. Geri donmek icin:
    git checkout $OLD_COMMIT
    docker compose up --build -d
Veriler bozulduysa en yeni yedek: ls -t \${BACKUP_DIR:-\$HOME/backups} | head
MSG
exit 1
