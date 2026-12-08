#!/bin/sh
# Container entrypoint.
# Started as root (the image default): if the directory of MAO_JOBS_DB_PATH is /data
# or below it (physical path), create it and make it, the directories created
# for it and what is in it owned by `mao` (a Render disk mounts root-owned at
# /data; files with more than one hard link are skipped); otherwise warn. Then
# run everything below as `mao` via setpriv. Started as another user (`-u 1000`):
# no chown, no privilege drop.
# Without LITESTREAM_REPLICA_URL: run the board as before.
# With it: restore the DB from the replica if the volume is empty, then run the
# board under `litestream replicate`, which streams WAL changes to the bucket.
# Arguments, if any, replace the board command (e.g. a one-off shell).
set -eu

# The only tree the entrypoint may create or chown: the data volume (Render's
# disk mount, the compose volume). Anything else is left alone.
data_root=/data

# Print the physical path of directory $1 without creating anything: the
# nearest existing ancestor resolved with cd -P/pwd -P, plus the missing
# components. Fails if a missing component is `..` or the existing ancestor is
# not a directory (e.g. a dangling symlink).
physical_dir() {
    dir=$1
    case "$dir" in /*) ;; *) dir="$(pwd -P)/$dir" ;; esac
    rest=""
    while [ ! -e "$dir" ] && [ ! -L "$dir" ]; do
        base=${dir##*/}
        dir=${dir%/*}
        [ -n "$dir" ] || dir=/
        case "$base" in
            ..) return 1 ;;
            ""|.) ;;
            *) rest="/$base$rest" ;;
        esac
    done
    [ -d "$dir" ] || return 1
    dir=$(cd -P "$dir" && pwd -P) || return 1
    [ "$dir" != / ] || dir=""
    echo "$dir$rest"
}

export MAO_JOBS_DB_PATH="${MAO_JOBS_DB_PATH:-/data/jobs.db}"
as_mao=""
if [ "$(id -u)" = 0 ]; then
    data_dir=$(physical_dir "$(dirname "$MAO_JOBS_DB_PATH")") || data_dir=""
    case "$data_dir" in
        "$data_root"|"$data_root"/*)
            # Chown from the topmost directory created below (not above
            # $data_root), so new intermediate dirs (/data/a of /data/a/b)
            # belong to mao too.
            top=$data_dir
            while [ "$top" != "$data_root" ] && [ ! -e "${top%/*}" ] && [ ! -L "${top%/*}" ]; do
                top=${top%/*}
            done
            mkdir -p "$data_dir"
            # Only entries not already owned by mao, so restarts touch nothing.
            # Never follow symlinks: find -P does not descend through them and
            # chown -h changes a link itself, not its target (a link
            # /data/x -> /etc/passwd must leave /etc/passwd alone).
            # Only dirs and entries with one link: a hard link planted in /data
            # to a file elsewhere (same filesystem) shares its inode, so
            # chowning it would chown that file.
            find -P "$top" \( -type d -o -links 1 \) ! -user mao -exec chown -h mao:mao {} + \
                || echo "entrypoint: could not chown $data_dir to mao" >&2
            ;;
        *)
            echo "entrypoint: warning: not chowning $MAO_JOBS_DB_PATH: its directory" \
                "is outside $data_root; put MAO_JOBS_DB_PATH under $data_root" >&2
            ;;
    esac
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

$as_mao litestream restore -config "$config" -if-db-not-exists -if-replica-exists "$MAO_JOBS_DB_PATH"
exec $as_mao litestream replicate -config "$config" -exec "python -m board"
