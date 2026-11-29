#!/bin/sh
# Container entrypoint (docs/design/deploy.md 5.8).
# Without LITESTREAM_REPLICA_URL: run the board as before.
# With it: restore the DB from the replica if the volume is empty, then run the
# board under `litestream replicate`, which streams WAL changes to the bucket.
# Arguments, if any, replace the board command (e.g. a one-off shell).
set -eu

if [ "$#" -gt 0 ]; then
    exec "$@"
fi

if [ -z "${LITESTREAM_REPLICA_URL:-}" ]; then
    exec python -m board
fi

# Read by deploy/litestream.yml. Cloudflare R2 takes region "auto".
export MAO_DB_PATH="${MAO_DB_PATH:-/data/mao.db}"
export LITESTREAM_REGION="${LITESTREAM_REGION:-auto}"
export LITESTREAM_ENDPOINT="${LITESTREAM_ENDPOINT:-}"
config=/app/deploy/litestream.yml

litestream restore -config "$config" -if-db-not-exists -if-replica-exists "$MAO_DB_PATH"
exec litestream replicate -config "$config" -exec "python -m board"
