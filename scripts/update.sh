#!/usr/bin/env bash
# Safe update of a running installation: back up, pull, rebuild, verify.
#
# Usage (on the server, from anywhere):
#   /path/to/secure-note/scripts/update.sh
#
# It never deletes data and never runs "docker compose down -v".
# If the new version fails, it stops and prints the rollback command; it does not roll back by itself.

set -euo pipefail

cd "$(dirname "$0")/.."

BACKUP_DIR="${BACKUP_DIR:-$HOME/backups}"
STAMP="$(date +%F-%H%M)"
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
WEB_CONTAINER="$(docker compose ps -q web || true)"
[ -n "$WEB_CONTAINER" ] || die "web konteyneri bulunamadi. Once 'docker compose up -d' ile baslatin."

# Name of the Docker volume that holds the database and uploaded files.
VOLUME="$(docker inspect "$WEB_CONTAINER" \
    --format '{{range .Mounts}}{{if eq .Destination "/app/storage"}}{{.Name}}{{end}}{{end}}')"
[ -n "$VOLUME" ] || die "Veri volume'u bulunamadi."

# --- 1. Backup -------------------------------------------------------------------

log "Yedek alınıyor (volume: $VOLUME, commit: $OLD_COMMIT)"
mkdir -p "$BACKUP_DIR"
docker compose stop web
# From here on the site is down. If anything fails, bring the previous version back up.
trap 'echo "Hata oluştu, eski sürüm yeniden başlatılıyor." >&2; docker compose start web >/dev/null 2>&1 || true' ERR
docker run --rm -v "$VOLUME":/data -v "$BACKUP_DIR":/backup alpine \
    tar -czf "/backup/storage-$STAMP.tar.gz" -C /data .
cp .env "$BACKUP_DIR/env-$STAMP.bak"
if ! tar -tzf "$BACKUP_DIR/storage-$STAMP.tar.gz" | grep -q 'app.db'; then
    docker compose start web >/dev/null
    die "Yedekte app.db bulunamadi. Guncelleme durduruldu, uygulama eski haliyle yeniden baslatildi."
fi
echo "Yedek: $BACKUP_DIR/storage-$STAMP.tar.gz"

# --- 2. Update -------------------------------------------------------------------

log "Kod guncelleniyor"
git pull --ff-only
NEW_COMMIT="$(git rev-parse --short HEAD)"

log "Yeniden derleniyor ve baslatiliyor"
docker compose up --build -d

# --- 3. Verify -------------------------------------------------------------------

log "Saglik kontrolu (en fazla 2 dakika)"
for _ in $(seq 1 40); do
    if curl -sf -m 5 "$HEALTH_URL" >/dev/null 2>&1; then
        trap - ERR  # the site is up again; later failures are not ours to undo
        echo "Uygulama yanit veriyor."
        log "Guncelleme tamamlandi: $OLD_COMMIT -> $NEW_COMMIT"
        echo "Simdi bir giris yapip bir notu indirerek kontrol edin."
        echo "Yedek: $BACKUP_DIR/storage-$STAMP.tar.gz"
        exit 0
    fi
    sleep 3
done

docker compose logs --tail 60 web
cat >&2 <<EOF

HATA: Uygulama 2 dakika icinde yanit vermedi.
Loglarin tamami yukarida. Geri donmek icin:
    git checkout $OLD_COMMIT
    docker compose up --build -d
Veriler bozulduysa yedek: $BACKUP_DIR/storage-$STAMP.tar.gz
EOF
exit 1
