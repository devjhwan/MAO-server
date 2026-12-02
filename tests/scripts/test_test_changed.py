"""scripts/test_changed.py: domain selection from changed files."""

import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "test_changed.py"

_spec = importlib.util.spec_from_file_location("test_changed_script", SCRIPT)
tc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(tc)

GRAPH = tc.import_graph(ROOT / "board")
ALL = set(GRAPH)


def test_graph_matches_board_imports():
    assert GRAPH == {
        "auth": {"core"},
        "core": set(),
        "events": {"auth", "core"},
        "projects": {"auth", "core", "events"},
        "tasks": {"core", "events", "workflows"},
        "workflows": {"auth", "core", "events", "projects", "tasks"},
    }


def test_core_runs_full_suite():
    assert tc.select(["board/core/db.py"], GRAPH) == (None, "board/core/db.py")


def test_core_tests_select_all_domains():
    assert tc.select(["tests/core/test_packaging.py"], GRAPH) == (ALL, None)


def test_leaf_domain_selects_itself():
    assert tc.select(["board/tasks/service.py"], GRAPH) == ({"tasks", "workflows"}, None)
    assert tc.select(["tests/workflows/test_requests.py"], GRAPH) == ({"tasks", "workflows"}, None)


def test_dependency_selects_dependents():
    assert tc.select(["board/projects/service.py"], GRAPH) == ({"projects", "tasks", "workflows"}, None)
    assert tc.select(["board/events/service.py"], GRAPH) == ({"events", "projects", "tasks", "workflows"}, None)


def test_union_of_changes():
    paths = ["board/auth/api.py", "tests/projects/test_projects.py"]
    assert tc.select(paths, GRAPH) == ({"auth", "events", "projects", "tasks", "workflows"}, None)


def test_windows_separators():
    assert tc.select(["board\\tasks\\api.py"], GRAPH) == ({"tasks", "workflows"}, None)


def test_no_changes_selects_nothing():
    assert tc.select([], GRAPH) == (set(), None)


@pytest.mark.parametrize(
    "path",
    [
        "tests/helpers.py",
        "tests/conftest.py",
        "pyproject.toml",
        "Dockerfile",
        "board/main.py",
        "board/service/common.py",
        "tests/scripts/test_test_changed.py",
        "scripts/test_changed.py",
        "README.md",
    ],
)
def test_other_paths_run_full_suite(path):
    assert tc.select(["board/tasks/api.py", path], GRAPH) == (None, path)


def test_transitive_dependents():
    graph = {"a": set(), "b": {"a"}, "c": {"b"}}
    assert tc.dependents(graph) == {"a": {"a", "b", "c"}, "b": {"b", "c"}, "c": {"c"}}


def test_import_graph_resolves_import_forms(tmp_path):
    board = tmp_path / "board"
    for name in ("a", "b", "c", "d", "e"):
        (board / name).mkdir(parents=True)
        (board / name / "__init__.py").write_text("")
    (board / "b" / "x.py").write_text("from board.a import thing\n")
    (board / "c" / "x.py").write_text("from board import a\nimport board.b.x\n")
    (board / "d" / "x.py").write_text("def f():\n    from ..c import x\n")
    (board / "e" / "x.py").write_text("from . import y\nimport os\n")
    assert tc.import_graph(board) == {"a": set(), "b": {"a"}, "c": {"a", "b"}, "d": {"c"}, "e": set()}


def test_pytest_targets_skip_missing_dirs(tmp_path):
    (tmp_path / "tests" / "a").mkdir(parents=True)
    assert tc.pytest_targets({"a", "b"}, tmp_path) == ["tests/a"]
    assert tc.pytest_targets(None, tmp_path) == []


def _git(repo, *args):
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
        cwd=repo, check=True, capture_output=True,
    )


def test_changed_files_includes_committed_uncommitted_untracked(tmp_path):
    _git(tmp_path, "init", "-q", "-b", "main")
    (tmp_path / "kept.txt").write_text("1")
    (tmp_path / "edited.txt").write_text("1")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-q", "-m", "base")
    assert tc.changed_files("main", tmp_path) == []

    _git(tmp_path, "checkout", "-q", "-b", "work")
    (tmp_path / "committed.txt").write_text("1")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-q", "-m", "work")
    (tmp_path / "edited.txt").write_text("2")
    (tmp_path / "new.txt").write_text("1")
    assert tc.changed_files("main", tmp_path) == ["committed.txt", "edited.txt", "new.txt"]


def test_dry_run_in_repo():
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--dry-run"], cwd=ROOT, capture_output=True, text=True
    )
    assert result.returncode == 0, result.stderr
    assert "Selected:" in result.stdout or "No changes" in result.stdout
