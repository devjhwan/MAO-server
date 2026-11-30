#!/bin/sh
# Runs on the Oracle VM (called over SSH by the CI deploy job, or by hand to roll back):
#   sh ~/mao/vm-deploy.sh ghcr.io/<owner>/mao-server:<tag>
# Pulls IMAGE, backs up the DB (scripts/backup_db.py, copied next to this file), stops the
# running board, then starts IMAGE (one instance, never two on the same DB) and waits for
# the container health check. Expects compose.vm.yml, backup_db.py and .env in its folder.
set -eu

if [ "$#" -ne 1 ]; then
    echo "usage: vm-deploy.sh IMAGE" >&2
    exit 2
fi
image="$1"
dir=$(cd "$(dirname "$0")" && pwd)
if [ ! -f "$dir/.env" ]; then
    echo "missing $dir/.env (VM-only secrets, see README)" >&2
    exit 1
fi
export MAO_IMAGE="$image"
compose="docker compose -f $dir/compose.vm.yml"

docker pull "$image"

# Consistent copy before migrations run (safe while the old board is still running).
mkdir -p "$dir/backups"
docker run --rm --user 0 -v mao-data:/data -v "$dir:/w" "$image" sh -c \
    'if [ -f /data/mao.db ]; then python /w/backup_db.py /data/mao.db "/w/backups/mao-$(date -u +%Y%m%dT%H%M%SZ).db"; fi'
# Keep the 10 newest backups.
ls -1t "$dir"/backups/mao-*.db 2>/dev/null | tail -n +11 | xargs -r rm -f

# Stop, then start.
$compose down
$compose up -d

i=0
while [ "$i" -lt 30 ]; do
    state=$(docker inspect -f '{{.State.Health.Status}}' mao-server 2>/dev/null || echo missing)
    if [ "$state" = healthy ]; then
        echo "mao-server healthy: $image"
        docker image prune -f >/dev/null
        exit 0
    fi
    i=$((i + 1))
    sleep 5
done
echo "mao-server not healthy (last state: $state)" >&2
$compose logs --tail 50 >&2
exit 1
