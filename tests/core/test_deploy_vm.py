"""CI workflow and Oracle VM deploy files (docs/design/deploy.md 5.1, 5.9, 5.11)."""

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
CI = REPO / ".github" / "workflows" / "ci.yml"
COMPOSE_VM = REPO / "deploy" / "compose.vm.yml"
CADDYFILE = REPO / "deploy" / "Caddyfile"
VM_DEPLOY = REPO / "deploy" / "vm-deploy.sh"
MAIN_ONLY = "if: github.event_name == 'push' && github.ref == 'refs/heads/main'"
SH = shutil.which("sh")


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _jobs() -> dict[str, str]:
    """Job name -> its block of lines in ci.yml (jobs are indented by two spaces)."""
    text = _read(CI).split("\njobs:\n", 1)[1]
    parts = re.split(r"^  ([\w-]+):\n", text, flags=re.M)
    return dict(zip(parts[1::2], parts[2::2]))


def test_ci_tests_on_pull_requests_and_main_pushes():
    head = _read(CI).split("\njobs:\n", 1)[0]
    assert re.search(r"^on:\n  pull_request:\n  push:\n    branches: \[main\]\n", head, re.M)
    test = _jobs()["test"]
    assert "if:" not in test and "needs:" not in test
    assert "pip install -e .[dev]" in test and "pytest -q" in test


def test_ci_builds_and_deploys_only_from_main():
    jobs = _jobs()
    assert set(jobs) == {"test", "image", "deploy"}
    assert "needs: test" in jobs["image"] and MAIN_ONLY in jobs["image"]
    assert "needs: image" in jobs["deploy"] and MAIN_ONLY in jobs["deploy"]
    assert "platforms: linux/amd64,linux/arm64" in jobs["image"]
    assert ":${{ github.sha }}" in jobs["image"] and ":latest" in jobs["image"]
    assert "packages: write" in jobs["image"]
    deploy = jobs["deploy"]
    assert "cancel-in-progress: false" in deploy
    assert 'sh ~/mao/vm-deploy.sh' in deploy and 'https://$MAO_DOMAIN/health' in deploy


def test_ci_copies_existing_files_and_holds_no_secrets():
    text = _read(CI)
    scp = re.search(r"scp -i \S+ (.+) \"\$VM:mao/\"", text).group(1).split()
    assert scp == ["deploy/compose.vm.yml", "deploy/vm-deploy.sh", "scripts/backup_db.py"]
    assert all((REPO / p).is_file() for p in scp)
    names = set(re.findall(r"secrets\.(\w+)", text))
    assert names == {"GITHUB_TOKEN", "VM_HOST", "VM_USER", "VM_SSH_KEY", "VM_SSH_KNOWN_HOSTS"}
    assert "vars.MAO_DOMAIN" in text
    assert not re.search(r"mao_[A-Za-z0-9_-]{20,}|BEGIN [A-Z ]*PRIVATE KEY", text)


def test_readme_lists_every_ci_secret():
    readme = _read(REPO / "README.md")
    for name in ("VM_HOST", "VM_USER", "VM_SSH_KEY", "VM_SSH_KNOWN_HOSTS", "MAO_DOMAIN"):
        assert f"`{name}`" in readme


def test_compose_vm_runs_one_private_authenticated_instance():
    compose = _read(COMPOSE_VM)
    assert not re.search(r"^\s+(build|deploy|replicas|scale):", compose, re.M)
    assert "container_name: mao-server" in compose
    assert re.findall(r'- "([^"]+)"', compose) == ["127.0.0.1:8000:8000"]
    assert "- mao-data:/data" in compose and "name: mao-data" in compose
    assert "- path: .env" in compose and 'MAO_AUTH: "on"' in compose
    assert "${MAO_IMAGE:-ghcr.io/" in compose
    assert "deploy/.env" in _read(REPO / ".gitignore")


def test_caddyfile_proxies_the_domain_to_loopback():
    caddy = _read(CADDYFILE)
    assert re.search(r"^\{\$MAO_DOMAIN\} \{$", caddy, re.M)
    assert "\treverse_proxy 127.0.0.1:8000\n" in caddy


def _run_vm_deploy(tmp_path, health="healthy", env_file=True):
    """Run vm-deploy.sh from a VM-like folder with fake `docker` and `sleep`."""
    vm = tmp_path / "mao"
    vm.mkdir(parents=True)
    shutil.copy(VM_DEPLOY, vm / "vm-deploy.sh")
    if env_file:
        (vm / ".env").write_text("MAO_ADMIN_TOKEN=x\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    log = tmp_path / "calls.log"
    (bindir / "docker").write_bytes(
        b'#!/bin/sh\nif [ "$1" = inspect ]; then echo "$FAKE_HEALTH"; exit 0; fi\n'
        b'echo "docker $* MAO_IMAGE=${MAO_IMAGE:-}" >> "$CALLS_LOG"\n'
    )
    (bindir / "sleep").write_bytes(b"#!/bin/sh\n")
    for f in bindir.iterdir():
        f.chmod(0o755)
    env = dict(os.environ, PATH=str(bindir) + os.pathsep + os.environ["PATH"],
               CALLS_LOG=str(log), FAKE_HEALTH=health)
    script = (vm / "vm-deploy.sh").as_posix()
    result = subprocess.run([SH, script, "ghcr.io/o/mao-server:abc"], env=env,
                            capture_output=True, text=True, timeout=60)
    calls = log.read_text().splitlines() if log.exists() else []
    return result, [re.sub(r"-f \S+compose\.vm\.yml", "-f compose.vm.yml", c) for c in calls]


@pytest.mark.skipif(SH is None, reason="needs a POSIX sh")
def test_vm_deploy_pulls_backs_up_then_stops_before_starting(tmp_path):
    result, calls = _run_vm_deploy(tmp_path)
    assert result.returncode == 0, result.stderr
    img = "MAO_IMAGE=ghcr.io/o/mao-server:abc"
    assert calls[0] == f"docker pull ghcr.io/o/mao-server:abc {img}"
    assert calls[1].startswith("docker run --rm --user 0 -v mao-data:/data -v ")
    assert "python /w/backup_db.py /data/mao.db" in calls[1]
    assert calls[2:5] == [
        f"docker compose -f compose.vm.yml down {img}",
        f"docker compose -f compose.vm.yml up -d {img}",
        f"docker image prune -f {img}",
    ]


@pytest.mark.skipif(SH is None, reason="needs a POSIX sh")
def test_vm_deploy_fails_when_unhealthy_or_without_env_file(tmp_path):
    result, calls = _run_vm_deploy(tmp_path / "a", health="unhealthy")
    assert result.returncode == 1 and "not healthy" in result.stderr
    assert calls[-1].startswith("docker compose -f compose.vm.yml logs")

    result, calls = _run_vm_deploy(tmp_path / "b", env_file=False)
    assert result.returncode == 1 and "missing" in result.stderr and calls == []
