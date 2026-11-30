"""Render Blueprint and CI workflow (docs/design/deploy.md 5.1, 5.10, 5.11, Q1).

PyYAML is not a dependency, so `load_yaml` parses the block-style subset these files
use (mappings, sequences, plain/quoted scalars, flow lists) and rejects anything else.
"""

import re
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
RENDER = REPO / "render.yaml"
CI = REPO / ".github" / "workflows" / "ci.yml"
SECRETS = {
    "MAO_ADMIN_TOKEN",
    "MAO_CORS_ORIGINS",
    "LITESTREAM_REPLICA_URL",
    "LITESTREAM_ENDPOINT",
    "LITESTREAM_ACCESS_KEY_ID",
    "LITESTREAM_SECRET_ACCESS_KEY",
}


def _strip_comment(line: str) -> str:
    quote = None
    for i, ch in enumerate(line):
        if quote:
            quote = None if ch == quote else quote
        elif ch in "'\"":
            quote = ch
        elif ch == "#" and (i == 0 or line[i - 1] in " \t"):
            return line[:i].rstrip()
    return line.rstrip()


def _scalar(text: str):
    if text == "":
        return None
    if text[0] in "'\"":
        if len(text) < 2 or text[-1] != text[0]:
            raise ValueError(f"unterminated quote: {text}")
        return text[1:-1]
    if text[0] == "[" and text[-1] == "]":
        inner = text[1:-1].strip()
        return [_scalar(p.strip()) for p in inner.split(",")] if inner else []
    if text[0] in "{|>&*!":
        raise ValueError(f"unsupported YAML: {text}")
    if text in ("true", "false"):
        return text == "true"
    if re.fullmatch(r"-?\d+", text):
        return int(text)
    return text


def _split_key(text: str):
    m = re.fullmatch(r"""("[^"]*"|'[^']*'|[^\s"'#\-\[{][^:]*?|-[^\s:][^:]*?):(?:\s+(.*))?""", text)
    if not m:
        return None
    return _scalar(m.group(1)), (m.group(2) or "").strip()


def load_yaml(text: str):
    if "\t" in text:
        raise ValueError("tabs are not allowed")
    lines = []
    for raw in text.splitlines():
        if raw.strip() in ("---",):
            continue
        content = _strip_comment(raw)
        if content.strip():
            lines.append([len(content) - len(content.lstrip(" ")), content.strip()])
    if not lines:
        return None

    def is_item(i):
        return lines[i][1] == "-" or lines[i][1].startswith("- ")

    def block(i, indent):
        if lines[i][0] != indent:
            raise ValueError(f"bad indent: {lines[i][1]}")
        return sequence(i, indent) if is_item(i) else mapping(i, indent)

    def child(i, indent, allow_same_indent_seq):
        """The block after `key:` or `-` on line i-1, or None."""
        if i < len(lines) and (lines[i][0] > indent
                               or (allow_same_indent_seq and lines[i][0] == indent and is_item(i))):
            return block(i, lines[i][0])
        return None, i

    def mapping(i, indent):
        out = {}
        while i < len(lines) and lines[i][0] == indent and not is_item(i):
            kv = _split_key(lines[i][1])
            if kv is None:
                raise ValueError(f"expected key: {lines[i][1]}")
            key, rest = kv
            if key in out:
                raise ValueError(f"duplicate key: {key}")
            if rest:
                out[key], i = _scalar(rest), i + 1
            else:
                out[key], i = child(i + 1, indent, True)
        if i < len(lines) and lines[i][0] > indent:
            raise ValueError(f"bad indent: {lines[i][1]}")
        return out, i

    def sequence(i, indent):
        out = []
        while i < len(lines) and lines[i][0] == indent and is_item(i):
            rest = lines[i][1][1:]
            item = rest.lstrip(" ")
            if not item:
                value, i = child(i + 1, indent, False)
            elif _split_key(item) is not None:
                lines[i] = [indent + 1 + len(rest) - len(item), item]
                value, i = mapping(i, lines[i][0])
            else:
                value, i = _scalar(item), i + 1
            out.append(value)
        if i < len(lines) and lines[i][0] > indent:
            raise ValueError(f"bad indent: {lines[i][1]}")
        return out, i

    value, end = block(0, lines[0][0])
    if end != len(lines):
        raise ValueError(f"unparsed: {lines[end][1]}")
    return value


def test_load_yaml_subset_and_rejects_the_rest():
    text = 'a: 1\nb:\n  - x: "on"  # c\n    y: [main, dev]\n  - plain\nc:\nd: false\n'
    assert load_yaml(text) == {"a": 1, "b": [{"x": "on", "y": ["main", "dev"]}, "plain"],
                               "c": None, "d": False}
    for bad in ("a: |\n  x\n", "a: 1\n   b: 2\n", "a: {b: 1}\n", "a: 1\na: 2\n"):
        with pytest.raises(ValueError):
            load_yaml(bad)


def _service():
    services = load_yaml(RENDER.read_text(encoding="utf-8"))["services"]
    assert len(services) == 1
    return services[0]


def test_render_runs_one_docker_web_service_with_a_disk():
    svc = _service()
    assert svc["type"] == "web" and svc["runtime"] == "docker"
    assert svc["plan"] == "starter" and svc["region"] == "frankfurt"
    assert svc["branch"] == "main" and svc["healthCheckPath"] == "/health"
    assert (REPO / svc["dockerfilePath"]).is_file() and svc["dockerContext"] == "."
    assert svc["disk"] == {"name": "mao-data", "mountPath": "/data", "sizeGB": 1}
    # A disk already means one instance; no scaling keys may say otherwise.
    assert not {"numInstances", "scaling"} & set(svc)


def test_render_env_sets_auth_and_db_path_and_asks_for_secrets():
    env = _service()["envVars"]
    keys = [e["key"] for e in env]
    assert len(keys) == len(set(keys))
    values = {e["key"]: e["value"] for e in env if "value" in e}
    assert values == {"PORT": "8000", "MAO_AUTH": "on", "MAO_DB_PATH": "/data/mao.db"}
    secrets = [e for e in env if "value" not in e]
    assert {e["key"] for e in secrets} == SECRETS
    assert all(set(e) == {"key", "sync"} and e["sync"] is False for e in secrets)
    # PORT is the port the image listens on.
    assert "MAO_PORT=8000" in (REPO / "Dockerfile").read_text(encoding="utf-8")


def test_render_and_ci_hold_no_secret_values():
    for path in (RENDER, CI):
        text = path.read_text(encoding="utf-8")
        assert not re.search(r"mao_[A-Za-z0-9_-]{20,}|BEGIN [A-Z ]*PRIVATE KEY|\$\{\{\s*secrets\.", text)


def test_ci_only_tests_on_pull_requests_and_main_pushes():
    ci = load_yaml(CI.read_text(encoding="utf-8"))
    assert ci["on"] == {"pull_request": None, "push": {"branches": ["main"]}}
    assert set(ci["jobs"]) == {"test"}
    test = ci["jobs"]["test"]
    assert "if" not in test and "needs" not in test
    runs = [s["run"] for s in test["steps"] if "run" in s]
    assert runs == ["pip install -e .[dev]", "pytest -q"]


def test_vm_deploy_files_are_gone():
    for name in ("deploy/compose.vm.yml", "deploy/vm-deploy.sh", "deploy/Caddyfile",
                 "tests/core/test_deploy_vm.py"):
        assert not (REPO / name).exists(), name


def test_readme_lists_render_secrets():
    readme = (REPO / "README.md").read_text(encoding="utf-8")
    assert "render.yaml" in readme
    for name in SECRETS:
        assert f"`{name}`" in readme
