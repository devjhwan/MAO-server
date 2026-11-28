"""Run pytest only for the board domains changed against a base branch.

Changed files are the diff between the merge base of --base and HEAD and the
working tree (committed, staged and unstaged changes), plus untracked files.

Selection rules:
- board/<d>/... or tests/<d>/... -> tests of domain d and of every domain that
  imports d, directly or transitively. The import graph is computed from the
  board/ sources, so it cannot drift from the code.
- board/core/..., any other path (tests/ root files, pyproject.toml,
  Dockerfile, board/main.py, docs, unknown dirs) -> full suite.
- No changes -> nothing runs, exit 0.

Usage:
    python scripts/test_changed.py [--base main] [--dry-run] [-- PYTEST_ARGS...]

The exit code is pytest's.
"""

from __future__ import annotations

import argparse
import ast
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PACKAGE = "board"
FULL_DOMAIN = "core"  # everything imports it; a change runs the full suite


def domains(board_dir: Path) -> list[str]:
    """Domain packages: direct subpackages of board/."""
    return sorted(p.name for p in board_dir.iterdir() if (p / "__init__.py").is_file())


def _imported_modules(tree: ast.AST, module: str, is_package: bool) -> set[str]:
    """Absolute dotted names imported by a module (relative imports resolved)."""
    names: set[str] = set()
    parts = module.split(".")
    package = parts if is_package else parts[:-1]
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = package[: len(package) - (node.level - 1)] if node.level > 1 else package
                prefix = ".".join(base)
                target = f"{prefix}.{node.module}" if node.module else prefix
            else:
                target = node.module or ""
            names.add(target)
            # `from board import tasks` imports the subpackage itself
            names.update(f"{target}.{alias.name}" for alias in node.names)
    return names


def import_graph(board_dir: Path) -> dict[str, set[str]]:
    """Map each domain to the other domains it imports."""
    known = domains(board_dir)
    graph: dict[str, set[str]] = {d: set() for d in known}
    for domain in known:
        for path in sorted((board_dir / domain).rglob("*.py")):
            rel = path.relative_to(board_dir.parent).with_suffix("")
            is_package = rel.name == "__init__"
            module = ".".join(rel.parts[:-1] if is_package else rel.parts)
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for name in _imported_modules(tree, module, is_package):
                parts = name.split(".")
                if len(parts) >= 2 and parts[0] == PACKAGE and parts[1] in graph and parts[1] != domain:
                    graph[domain].add(parts[1])
    return graph


def dependents(graph: dict[str, set[str]]) -> dict[str, set[str]]:
    """Map each domain to itself plus every domain importing it, transitively."""
    reverse: dict[str, set[str]] = {d: set() for d in graph}
    for domain, imports in graph.items():
        for imported in imports:
            reverse[imported].add(domain)
    closure: dict[str, set[str]] = {}
    for domain in graph:
        seen = {domain}
        stack = [domain]
        while stack:
            for user in reverse[stack.pop()]:
                if user not in seen:
                    seen.add(user)
                    stack.append(user)
        closure[domain] = seen
    return closure


def select(paths: list[str], graph: dict[str, set[str]]) -> tuple[set[str] | None, str | None]:
    """Domains whose tests must run for the changed paths.

    Returns (None, reason) for the full suite, (set(), None) when nothing
    changed, else (domains, None).
    """
    closure = dependents(graph)
    selected: set[str] = set()
    for raw in paths:
        path = raw.replace("\\", "/")
        parts = path.split("/")
        if len(parts) >= 3 and parts[0] in (PACKAGE, "tests") and parts[1] in graph:
            domain = parts[1]
            if parts[0] == PACKAGE and domain == FULL_DOMAIN:
                return None, path
            selected |= closure[domain]
        else:
            return None, path
    return selected, None


def _git(*args: str, cwd: Path) -> str:
    result = subprocess.run(
        ["git", *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8", check=False
    )
    if result.returncode != 0:
        raise SystemExit(f"git {' '.join(args)} failed: {result.stderr.strip()}")
    return result.stdout


def changed_files(base: str, cwd: Path) -> list[str]:
    """Files changed vs the merge base of base and HEAD, plus uncommitted and untracked."""
    merge_base = _git("merge-base", base, "HEAD", cwd=cwd).strip()
    tracked = _git("diff", "--name-only", "--no-renames", merge_base, cwd=cwd).splitlines()
    untracked = _git("ls-files", "--others", "--exclude-standard", cwd=cwd).splitlines()
    return sorted({p for p in tracked + untracked if p})


def pytest_targets(selected: set[str] | None, root: Path) -> list[str]:
    """pytest targets: the full suite, or the existing test dirs of the domains."""
    if selected is None:
        return []
    return [f"tests/{d}" for d in sorted(selected) if (root / "tests" / d).is_dir()]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--base", default="main", help="base branch to diff against (default: main)")
    parser.add_argument("--dry-run", action="store_true", help="print the selected test paths, don't run")
    parser.add_argument("pytest_args", nargs="*", help="extra pytest arguments (after --)")
    args = parser.parse_args(argv)

    changed = changed_files(args.base, ROOT)
    if not changed:
        print(f"No changes vs {args.base}: no tests to run.")
        return 0

    selected, reason = select(changed, import_graph(ROOT / PACKAGE))
    targets = pytest_targets(selected, ROOT)
    if selected is None:
        print(f"{len(changed)} changed file(s); full suite ({reason})")
    elif not targets:
        # domains changed but none has a test dir: be safe and run everything
        print(f"{len(changed)} changed file(s); no domain test dirs for {sorted(selected)}, full suite")
    else:
        print(f"{len(changed)} changed file(s); domains: {', '.join(sorted(selected))}")
    print("Selected:", " ".join(targets) if targets else "tests (full suite)", flush=True)
    if args.dry_run:
        return 0

    command = [sys.executable, "-m", "pytest", *targets, *args.pytest_args]
    return subprocess.call(command, cwd=ROOT)


if __name__ == "__main__":
    sys.exit(main())
