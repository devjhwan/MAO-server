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
    assert 'if [ -z "${LITESTREAM_REPLICA_URL:-}" ]; then\n    exec python -m board\nfi' in script
    assert "litestream restore -config \"$config\" -if-db-not-exists -if-replica-exists \"$MAO_DB_PATH\"" in script
    assert 'exec litestream replicate -config "$config" -exec "python -m board"' in script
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


def _run_entrypoint(tmp_path, env_extra, *args):
    """Run deploy/entrypoint.sh with fake `python` and `litestream` that log their argv."""
    bindir = tmp_path / "bin"
    bindir.mkdir(parents=True)
    log = tmp_path / "calls.log"
    for name in ("python", "litestream"):
        fake = bindir / name
        fake.write_bytes(f'#!/bin/sh\necho "{name} $*" >> "$CALLS_LOG"\n'.encode())
        fake.chmod(0o755)
    env = {k: v for k, v in os.environ.items() if not k.startswith(("LITESTREAM_", "MAO_"))}
    env.update(PATH=str(bindir) + os.pathsep + env["PATH"], CALLS_LOG=str(log), **env_extra)
    result = subprocess.run([SH, str(ENTRYPOINT), *args], env=env, capture_output=True, text=True, timeout=30)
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
    assert {"board", "board.auth", "board.core", "board.statuses"} <= on_disk
    missing = on_disk - _packaged(cfg, on_disk)
    assert not missing, f"left out of the built package: {sorted(missing)}"
    for pkg in cfg.get("package-data", {}):
        assert pkg in on_disk, pkg


def test_build_check_catches_a_hand_written_list_missing_a_package():
    on_disk = _board_packages()
    old = {"packages": ["board", "board.core", "board.projects", "board.statuses", "board.tasks", "board.workflow"]}
    assert "board.auth" in on_disk - _packaged(old, on_disk)
    assert "board.auth" in on_disk - _packaged({"packages": {"find": {"include": ["board"]}}}, on_disk)
