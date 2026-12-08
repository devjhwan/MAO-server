"""The Docker files agree with the code and pyproject.toml."""

import fnmatch
import os
import re
import shutil
import subprocess
import tomllib
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
ENTRYPOINT = REPO / "deploy" / "entrypoint.sh"
LITESTREAM_YML = REPO / "deploy" / "litestream.yml"


def _dockerfile() -> str:
    return (REPO / "Dockerfile").read_text(encoding="utf-8")


def test_dockerfile_copies_existing_paths_and_deps_match():
    dockerfile = _dockerfile()
    copied = []
    for line in dockerfile.splitlines():
        if line.startswith("COPY ") and "--from=" not in line:
            copied.append(line.split()[1])
            assert (REPO / line.split()[1]).exists(), line
    assert copied == ["board", "deploy"]
    deps = tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))["project"]["dependencies"]
    for dep in deps:
        assert f'"{dep}"' in dockerfile, dep


def test_app_version_matches_pyproject(client):
    project = tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    assert client.app.version == project["version"]


def test_dockerignore_sends_the_copied_paths():
    ignore = (REPO / ".dockerignore").read_text(encoding="utf-8").splitlines()
    assert "*" in ignore and "!board" in ignore and "!deploy" in ignore


def test_dockerfile_pins_litestream_and_uses_the_entrypoint():
    dockerfile = _dockerfile()
    stage = re.search(r"^FROM litestream/litestream:(\S+) AS litestream$", dockerfile, re.M)
    assert stage and re.fullmatch(r"\d+\.\d+\.\d+", stage.group(1)), "pin an exact Litestream version"
    assert "COPY --from=litestream /usr/local/bin/litestream /usr/local/bin/litestream" in dockerfile
    assert 'ENTRYPOINT ["/bin/sh", "/app/deploy/entrypoint.sh"]' in dockerfile
    assert "\nCMD " not in dockerfile  # the entrypoint starts the board itself
    assert "ENV PYTHONDONTWRITEBYTECODE" in dockerfile and "MAO_DB_PATH=/data/mao.db" in dockerfile


def test_entrypoint_runs_the_board_with_or_without_litestream():
    script = ENTRYPOINT.read_text(encoding="utf-8")
    assert script.startswith("#!/bin/sh\n") and "\r" not in script
    assert 'if [ -z "${LITESTREAM_REPLICA_URL:-}" ]; then\n    exec $as_mao python -m board\nfi' in script
    assert "$as_mao litestream restore -config \"$config\" -if-db-not-exists -if-replica-exists \"$MAO_DB_PATH\"" in script
    assert 'exec $as_mao litestream replicate -config "$config" -exec "python -m board"' in script
    assert "config=/app/deploy/litestream.yml" in script


def test_litestream_config_reads_everything_from_env():
    text = LITESTREAM_YML.read_text(encoding="utf-8")
    body = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
    assert "path: ${MAO_DB_PATH}" in body
    assert "url: ${LITESTREAM_REPLICA_URL}" in body
    assert "endpoint: ${LITESTREAM_ENDPOINT}" in body
    # No secrets in files: Litestream reads the keys from its own env vars.
    assert "access-key-id" not in body and "secret-access-key" not in body


def test_compose_keeps_the_volume_and_loopback_port():
    compose = (REPO / "docker-compose.yml").read_text(encoding="utf-8")
    assert "name: mao-server" in compose and "- mao-data:/data" in compose
    assert '"127.0.0.1:${MAO_PORT:-8000}:8000"' in compose
    # Local compose sets no replica: the container runs the board as before.
    assert "LITESTREAM" not in compose


SH = shutil.which("sh")


def _run_entrypoint(tmp_path, env_extra, *args, uid=1000, data_root=None):
    """Run deploy/entrypoint.sh with fake commands that log their argv.

    `id -u` prints `uid`; fake `setpriv` logs and then runs what follows `--`;
    `find` (the chown step) only logs. `data_root` replaces the script's /data
    allowlist root (a copy of the script is run).
    """
    bindir = tmp_path / "bin"
    bindir.mkdir(parents=True)
    log = tmp_path / "calls.log"
    fakes = {
        "python": 'echo "python $*" >> "$CALLS_LOG"',
        "litestream": 'echo "litestream $*" >> "$CALLS_LOG"',
        "find": 'echo "find $*" >> "$CALLS_LOG"',
        "id": f"echo {uid}",
        "setpriv": 'echo "setpriv $*" >> "$CALLS_LOG"\nwhile [ "$1" != "--" ]; do shift; done\nshift\nexec "$@"',
    }
    for name, body in fakes.items():
        fake = bindir / name
        fake.write_bytes(f"#!/bin/sh\n{body}\n".encode())
        fake.chmod(0o755)
    env = {k: v for k, v in os.environ.items() if not k.startswith(("LITESTREAM_", "MAO_"))}
    env.update(PATH=str(bindir) + os.pathsep + env["PATH"], CALLS_LOG=str(log), **env_extra)
    script = ENTRYPOINT
    if data_root is not None:
        text = ENTRYPOINT.read_text(encoding="utf-8")
        assert "\ndata_root=/data\n" in text
        script = tmp_path / "entrypoint.sh"
        script.write_bytes(text.replace("\ndata_root=/data\n", f"\ndata_root={data_root}\n").encode())
    result = subprocess.run([SH, str(script), *args], env=env, capture_output=True, text=True, timeout=30)
    (tmp_path / "stderr.log").write_text(result.stderr)
    assert result.returncode == 0, result.stderr
    return log.read_text().splitlines()


@pytest.mark.skipif(SH is None, reason="needs a POSIX sh")
def test_entrypoint_without_replica_url_runs_the_board(tmp_path):
    assert _run_entrypoint(tmp_path, {}) == ["python -m board"]
    assert _run_entrypoint(tmp_path / "x", {"LITESTREAM_REPLICA_URL": ""}) == ["python -m board"]


@pytest.mark.skipif(SH is None, reason="needs a POSIX sh")
def test_entrypoint_with_replica_url_restores_then_replicates(tmp_path):
    calls = _run_entrypoint(tmp_path, {"LITESTREAM_REPLICA_URL": "s3://bucket/mao.db"})
    assert calls == [
        "litestream restore -config /app/deploy/litestream.yml -if-db-not-exists -if-replica-exists /data/mao.db",
        "litestream replicate -config /app/deploy/litestream.yml -exec python -m board",
    ]


@pytest.mark.skipif(SH is None, reason="needs a POSIX sh")
def test_entrypoint_runs_given_arguments_instead(tmp_path):
    assert _run_entrypoint(tmp_path, {"LITESTREAM_REPLICA_URL": "s3://b/p"}, "python", "-V") == ["python -V"]


DROP = "setpriv --reuid=mao --regid=mao --init-groups --"


def test_dockerfile_starts_as_root_and_the_entrypoint_drops_to_mao():
    # Render mounts its disk root-owned at /data: the container must start as
    # root so the entrypoint can chown the data dir, then run as mao (uid 1000).
    dockerfile = _dockerfile()
    assert not re.search(r"^USER ", dockerfile, re.M), "the entrypoint drops privileges itself"
    assert "useradd --create-home --uid 1000 mao" in dockerfile
    script = ENTRYPOINT.read_text(encoding="utf-8")
    assert 'if [ "$(id -u)" = 0 ]; then' in script
    assert f'as_mao="{DROP}"' in script
    # Every exec and the restore go through the drop.
    for line in script.splitlines():
        stripped = line.strip()
        if stripped.startswith("exec ") or stripped.startswith("litestream ") or "litestream restore" in stripped:
            assert "$as_mao" in stripped, line


def _physical(path) -> str:
    """`path` (an existing dir) as the shell's pwd -P spells it (e.g. /c/... under Git Bash)."""
    out = subprocess.run([SH, "-c", 'cd -P "$1" && pwd -P', "sh", Path(path).as_posix()],
                         capture_output=True, text=True, check=True)
    return out.stdout.strip()


def _volume(tmp_path):
    """A stand-in for the /data volume: (its path, the root to allow as pwd -P spells it)."""
    (tmp_path / "disk").mkdir()
    return tmp_path / "disk" / "data", _physical(tmp_path / "disk") + "/data"


def _chown(dir_):
    return f"find -P {dir_} ( -type d -o -links 1 ) ! -user mao -exec chown -h mao:mao {{}} +"


def _warned(tmp_path) -> bool:
    return "not chowning" in (tmp_path / "stderr.log").read_text()


@pytest.mark.skipif(SH is None, reason="needs a POSIX sh")
def test_entrypoint_as_root_chowns_the_data_dir_then_drops_to_mao(tmp_path):
    data, root = _volume(tmp_path)  # does not exist yet: the entrypoint makes it
    db = root + "/mao.db"
    calls = _run_entrypoint(tmp_path / "p", {"MAO_DB_PATH": db}, uid=0, data_root=root)
    assert data.is_dir()
    chown = _chown(root)
    assert calls == [chown, DROP + " python -m board", "python -m board"]

    env = {"MAO_DB_PATH": db, "LITESTREAM_REPLICA_URL": "s3://b/p"}
    calls = _run_entrypoint(tmp_path / "r", env, uid=0, data_root=root)
    assert calls == [
        chown,
        f"{DROP} litestream restore -config /app/deploy/litestream.yml -if-db-not-exists -if-replica-exists {db}",
        f"litestream restore -config /app/deploy/litestream.yml -if-db-not-exists -if-replica-exists {db}",
        f"{DROP} litestream replicate -config /app/deploy/litestream.yml -exec python -m board",
        "litestream replicate -config /app/deploy/litestream.yml -exec python -m board",
    ]

    calls = _run_entrypoint(tmp_path / "a", {"MAO_DB_PATH": db}, "python", "-V", uid=0, data_root=root)
    assert calls == [chown, DROP + " python -V", "python -V"]


@pytest.mark.skipif(SH is None, reason="needs a POSIX sh")
def test_entrypoint_allows_a_subdirectory_of_the_data_root(tmp_path):
    data, root = _volume(tmp_path)
    data.mkdir()
    calls = _run_entrypoint(tmp_path / "p", {"MAO_DB_PATH": root + "/sub/mao.db"},
                            uid=0, data_root=root)
    assert (data / "sub").is_dir()
    assert calls == [_chown(root + "/sub"), DROP + " python -m board", "python -m board"]
    assert not _warned(tmp_path / "p")


def test_entrypoint_allowlists_only_the_data_root():
    script = ENTRYPOINT.read_text(encoding="utf-8")
    assert "\ndata_root=/data\n" in script
    assert "is_system_dir" not in script
    # mkdir only inside the allowlist branch, after the physical path check.
    assert script.count("mkdir ") == 1
    assert script.index('"$data_root"|"$data_root"/*)') < script.index('mkdir -p "$data_dir"')


FIND_LINE = r'find -P "$top" \( -type d -o -links 1 \) ! -user mao -exec chown -h mao:mao {} + ' + "\\"


def test_entrypoint_chown_never_follows_symlinks():
    # A root-owned link /data/x -> /etc/passwd on the volume must not hand
    # /etc/passwd to mao: find must not follow links (-P, never -L/-H or
    # -follow) and chown must change the link itself (-h).
    script = ENTRYPOINT.read_text(encoding="utf-8")
    finds = [line.strip() for line in script.splitlines() if line.strip().startswith("find ")]
    assert finds == [FIND_LINE]
    assert not re.search(r"\bfind\b.*\s(-L|-H|-follow)\b", script)
    for line in script.splitlines():
        if "chown " in line and not line.lstrip().startswith(("#", "||", "echo")):
            assert "chown -h " in line, line


@pytest.mark.skipif(SH is None, reason="needs a POSIX sh")
def test_entrypoint_chown_skips_hard_linked_files(tmp_path):
    # A hard link /data/x to a file elsewhere shares its inode: chowning it
    # would chown that file. The script's find selects only dirs and entries
    # with one link (run for real here, printing instead of chowning).
    data = tmp_path / "data"
    (data / "sub").mkdir(parents=True)
    (data / "mao.db").write_text("db")
    outside = tmp_path / "passwd"
    outside.write_text("root")
    try:
        os.link(outside, data / "planted")
    except OSError:
        pytest.skip("cannot create hard links here")
    selection = FIND_LINE.split('"$top" ', 1)[1].split(" ! -user mao", 1)[0]
    assert selection == r"\( -type d -o -links 1 \)"
    out = subprocess.run([SH, "-c", f'find -P "$1" {selection} -print', "sh", data.as_posix()],
                         capture_output=True, text=True, check=True)
    assert {Path(line).name for line in out.stdout.splitlines()} == {"data", "sub", "mao.db"}


@pytest.mark.skipif(SH is None, reason="needs a POSIX sh")
@pytest.mark.parametrize("existing, top", [
    (None, ""),       # no volume yet: chown from the data root itself
    ("", "/a"),       # /data exists: /data/a and /data/a/b are new
    ("/a", "/a/b"),   # /data/a exists: only /data/a/b is new
    ("/a/b", "/a/b"),  # all there: just the db dir
])
def test_entrypoint_chowns_new_intermediate_dirs(tmp_path, existing, top):
    data, root = _volume(tmp_path)
    if existing is not None:
        Path(str(data) + existing).mkdir(parents=True)
    calls = _run_entrypoint(tmp_path / "p", {"MAO_DB_PATH": root + "/a/b/x.db"},
                            uid=0, data_root=root)
    assert (data / "a" / "b").is_dir()
    assert calls == [_chown(root + top), DROP + " python -m board", "python -m board"]


def _assert_refused(tmp_path, calls):
    assert calls == [DROP + " python -m board", "python -m board"]  # no find: nothing chowned
    assert _warned(tmp_path)


@pytest.mark.skipif(SH is None, reason="needs a POSIX sh")
@pytest.mark.parametrize("db_dir", ["/app", "/usr/local", "/etc", "/", "/proc", "/var/lib", "/tmp/x"])
def test_entrypoint_refuses_directories_outside_data(tmp_path, db_dir):
    # The real script (root /data): anything else is warned about, not chowned.
    db = db_dir.rstrip("/") + "/x.db"
    _assert_refused(tmp_path, _run_entrypoint(tmp_path, {"MAO_DB_PATH": db}, uid=0))


@pytest.mark.skipif(SH is None, reason="needs a POSIX sh")
def test_entrypoint_refuses_a_symlink_on_the_volume_to_outside(tmp_path):
    # /data/lnk -> /var/lib with MAO_DB_PATH=/data/lnk/x.db must not chown /var/lib.
    data, root = _volume(tmp_path)
    data.mkdir()
    outside = tmp_path / "var" / "lib"
    outside.mkdir(parents=True)
    try:
        os.symlink(outside, data / "lnk", target_is_directory=True)
    except OSError:
        pytest.skip("cannot create symlinks here")
    calls = _run_entrypoint(tmp_path / "p", {"MAO_DB_PATH": root + "/lnk/x.db"},
                            uid=0, data_root=root)
    _assert_refused(tmp_path / "p", calls)
    calls = _run_entrypoint(tmp_path / "q", {"MAO_DB_PATH": root + "/lnk/new/x.db"},
                            uid=0, data_root=root)
    _assert_refused(tmp_path / "q", calls)
    assert not (outside / "new").exists()


@pytest.mark.skipif(SH is None, reason="needs a POSIX sh")
def test_entrypoint_refuses_a_dangling_symlink_without_failing(tmp_path):
    data, root = _volume(tmp_path)
    data.mkdir()
    try:
        os.symlink(tmp_path / "gone", data / "dang", target_is_directory=True)
    except OSError:
        pytest.skip("cannot create symlinks here")
    calls = _run_entrypoint(tmp_path / "p", {"MAO_DB_PATH": root + "/dang/x.db"},
                            uid=0, data_root=root)
    _assert_refused(tmp_path / "p", calls)
    assert not (tmp_path / "gone").exists()


@pytest.mark.skipif(SH is None, reason="needs a POSIX sh")
@pytest.mark.parametrize("volume_exists", [True, False])
def test_entrypoint_refuses_dotdot_and_creates_nothing(tmp_path, volume_exists):
    # /data/../usr/foo/x.db must not create /usr/foo (nothing is made before the check).
    data, root = _volume(tmp_path)
    if volume_exists:
        data.mkdir()
    calls = _run_entrypoint(tmp_path / "p", {"MAO_DB_PATH": root + "/../usr/foo/x.db"},
                            uid=0, data_root=root)
    _assert_refused(tmp_path / "p", calls)
    assert not (tmp_path / "disk" / "usr").exists()
    assert data.exists() == volume_exists


@pytest.mark.skipif(SH is None, reason="needs a POSIX sh")
def test_entrypoint_as_non_root_neither_chowns_nor_drops(tmp_path):
    calls = _run_entrypoint(tmp_path, {"LITESTREAM_REPLICA_URL": "s3://b/p"}, uid=1000)
    assert not any(c.startswith(("find", "setpriv")) for c in calls)


def _board_packages() -> set[str]:
    """Every package under board/ on disk (dirs with an __init__.py)."""
    return {
        ".".join(init.parent.relative_to(REPO).parts)
        for init in (REPO / "board").rglob("__init__.py")
        if "__pycache__" not in init.parts
    }


def _packaged(setuptools_cfg: dict, candidates: set[str]) -> set[str]:
    """Which candidates the [tool.setuptools] config puts in a non-editable build."""
    if "packages" in setuptools_cfg and isinstance(setuptools_cfg["packages"], list):
        return candidates & set(setuptools_cfg["packages"])
    find = setuptools_cfg.get("packages", {}).get("find", {})
    assert find.get("where", ["."]) == ["."], "test assumes packages are found from the repo root"
    include = find.get("include", ["*"])
    exclude = find.get("exclude", [])
    return {
        name
        for name in candidates
        if any(fnmatch.fnmatchcase(name, p) for p in include)
        and not any(fnmatch.fnmatchcase(name, p) for p in exclude)
    }


def test_build_includes_every_board_subpackage():
    # A non-editable `pip install .` ships only what [tool.setuptools] selects.
    cfg = tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))["tool"]["setuptools"]
    on_disk = _board_packages()
    assert {"board", "board.auth", "board.core", "board.events", "board.workflows"} <= on_disk
    missing = on_disk - _packaged(cfg, on_disk)
    assert not missing, f"left out of the built package: {sorted(missing)}"
    for pkg in cfg.get("package-data", {}):
        assert pkg in on_disk, pkg


def test_build_check_catches_a_hand_written_list_missing_a_package():
    on_disk = _board_packages()
    old = {"packages": ["board", "board.core", "board.events", "board.projects", "board.tasks", "board.workflows"]}
    assert "board.auth" in on_disk - _packaged(old, on_disk)
    assert "board.auth" in on_disk - _packaged({"packages": {"find": {"include": ["board"]}}}, on_disk)
