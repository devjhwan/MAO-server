#!/bin/sh
# Container entrypoint (docs/design/deploy.md 5.8).
# Started as root (the image default): make the directory of MAO_DB_PATH and
# what is in it owned by `mao` (a Render disk mounts root-owned at /data), then
# run everything below as `mao` via setpriv. Started as another user (`-u 1000`):
# no chown, no privilege drop.
# Without LITESTREAM_REPLICA_URL: run the board as before.
# With it: restore the DB from the replica if the volume is empty, then run the
# board under `litestream replicate`, which streams WAL changes to the bucket.
# Arguments, if any, replace the board command (e.g. a one-off shell).
set -eu

export MAO_DB_PATH="${MAO_DB_PATH:-/data/mao.db}"
as_mao=""
if [ "$(id -u)" = 0 ]; then
    data_dir=$(dirname "$MAO_DB_PATH")
    mkdir -p "$data_dir"
    if [ "$data_dir" != "/" ]; then
        # Only entries not already owned by mao, so restarts touch nothing.
        find "$data_dir" ! -user mao -exec chown mao:mao {} + \
            || echo "entrypoint: could not chown $data_dir to mao" >&2
    fi
    export HOME=/home/mao
    as_mao="setpriv --reuid=mao --regid=mao --init-groups --"
fi

if [ "$#" -gt 0 ]; then
    exec $as_mao "$@"
fi

if [ -z "${LITESTREAM_REPLICA_URL:-}" ]; then
    exec $as_mao python -m board
fi

# Read by deploy/litestream.yml. Cloudflare R2 takes region "auto".
export LITESTREAM_REGION="${LITESTREAM_REGION:-auto}"
export LITESTREAM_ENDPOINT="${LITESTREAM_ENDPOINT:-}"
config=/app/deploy/litestream.yml

$as_mao litestream restore -config "$config" -if-db-not-exists -if-replica-exists "$MAO_DB_PATH"
exec $as_mao litestream replicate -config "$config" -exec "python -m board"
