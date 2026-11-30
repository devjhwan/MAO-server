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

# True if $1 is a system directory the entrypoint must never hand to mao.
is_system_dir() {
    case "$1" in
        /|/app|/app/*|/usr|/usr/*|/etc|/etc/*|/bin|/bin/*|/sbin|/sbin/*|/lib*|\
        /home|/root|/root/*|/var|/opt|/boot|/boot/*|/proc|/proc/*|/sys|/sys/*|\
        /dev|/dev/*|/run|/tmp) return 0 ;;
    esac
    return 1
}

export MAO_DB_PATH="${MAO_DB_PATH:-/data/mao.db}"
as_mao=""
if [ "$(id -u)" = 0 ]; then
    data_dir=$(dirname "$MAO_DB_PATH")
    # Checked as written (before mkdir) and again as the physical path
    # (symlinks and .. resolved), which is what would really be chowned.
    if ! is_system_dir "$data_dir"; then
        mkdir -p "$data_dir"
        data_dir=$(cd "$data_dir" && pwd -P)
    fi
    if is_system_dir "$data_dir"; then
        echo "entrypoint: warning: not chowning system directory $data_dir;" \
            "put MAO_DB_PATH on a data volume such as /data" >&2
    else
        # Only entries not already owned by mao, so restarts touch nothing.
        # Never follow symlinks: find -P does not descend through them and
        # chown -h changes a link itself, not its target (a link
        # /data/x -> /etc/passwd must leave /etc/passwd alone).
        find -P "$data_dir" ! -user mao -exec chown -h mao:mao {} + \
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
