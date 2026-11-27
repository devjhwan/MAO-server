"""The Docker files agree with the code and pyproject.toml."""

import tomllib
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent


def test_dockerfile_copies_existing_paths_and_deps_match():
    dockerfile = (REPO / "Dockerfile").read_text(encoding="utf-8")
    for line in dockerfile.splitlines():
        if line.startswith("COPY "):
            assert (REPO / line.split()[1]).exists(), line
    deps = tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))["project"]["dependencies"]
    for dep in deps:
        assert f'"{dep}"' in dockerfile, dep


def test_compose_keeps_the_volume_and_loopback_port():
    compose = (REPO / "docker-compose.yml").read_text(encoding="utf-8")
    assert "name: mao-server" in compose and "- mao-data:/data" in compose
    assert '"127.0.0.1:${MAO_PORT:-8000}:8000"' in compose
