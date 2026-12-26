"""Step 1 (Watch): run pytest once and observe environment variable reads and writes."""

from __future__ import annotations

import ast
import json
import os
import subprocess
import sys
import tempfile
import time
from collections import defaultdict, deque
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from untried.models import EnvReadEvent, EnvWriteEvent, WatchResult

_IGNORED_DIRS: frozenset[str] = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        ".venv",
        "venv",
        "__pycache__",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        ".tox",
        ".nox",
        ".untried",
        "node_modules",
        "build",
        "dist",
    }
)


def untried_src_dir() -> Path:
    """Return the directory containing the ``untried`` package for subprocess PYTHONPATH."""
    return Path(__file__).resolve().parent.parent


def build_subprocess_env(
    project_root: Path,
    trace_out: Path,
    *,
    extra_env: dict[str, str] | None = None,
    block_network: bool = False,
) -> dict[str, str]:
    """Build subprocess environment variables for running ``untried._pytest_exec``."""
    env = os.environ.copy()
    src_dir = str(untried_src_dir())
    existing_py_path = env.get("PYTHONPATH", "")
    path_parts = [src_dir]
    if existing_py_path:
        path_parts.append(existing_py_path)
    env["PYTHONPATH"] = os.pathsep.join(path_parts)
    env["UNTRIED_PROJECT_ROOT"] = str(project_root.resolve())
    env["UNTRIED_TRACE_OUT"] = str(trace_out.resolve())
    env.pop("UNTRIED_EXCLUDE_PATHS", None)
    env["UNTRIED_BLOCK_NETWORK"] = "1" if block_network else "0"
    if extra_env:
        env.update(extra_env)
    return env


def _iter_python_files(project_root: Path) -> list[Path]:
    result: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(project_root):
        dirnames[:] = sorted(
            d for d in dirnames if d not in _IGNORED_DIRS and not d.endswith(".egg-info")
        )
        for fname in sorted(filenames):
            if fname.endswith(".py"):
                result.append(Path(dirpath) / fname)
    return result


def _module_names_for_file(rel_path: Path) -> list[str]:
    """Return plausible importable module names for a project-relative Python file."""
    parts = list(rel_path.with_suffix("").parts)
    if not parts:
        return []
    if parts[-1] == "__init__":
        parts = parts[:-1]
    if not parts:
        return []
    names = [".".join(parts)]
    # Handle standard src/ layout where src/pkg/mod.py is imported as pkg.mod.
    if parts[0] == "src" and len(parts) > 1:
        names.append(".".join(parts[1:]))
    return names


def _extract_imported_modules(tree: ast.AST, current_module: str | None) -> set[str]:
    imported: set[str] = set()
    pkg_parts = current_module.split(".")[:-1] if current_module else []

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported.add(alias.name)
        elif isinstance(node, ast.ImportFrom):
            base: str | None = None
            if node.level > 0:
                if pkg_parts:
                    up = node.level - 1
                    prefix = pkg_parts[: len(pkg_parts) - up] if up <= len(pkg_parts) else []
                    base = ".".join([*prefix, node.module]) if node.module else ".".join(prefix)
            else:
                base = node.module

            if base:
                imported.add(base)
                for alias in node.names:
                    if alias.name != "*":
                        imported.add(f"{base}.{alias.name}")
    return imported


def build_module_importers(
    project_root: Path,
    collected_tests: Sequence[str],
) -> dict[str, tuple[str, ...]]:
    """Map each project source file to collected test files that transitively import it."""
    root = project_root.resolve()
    py_files = _iter_python_files(root)

    mod_to_rel: dict[str, str] = {}
    rel_to_primary_mod: dict[str, str] = {}
    for path in py_files:
        rel = path.relative_to(root)
        rel_str = rel.as_posix()
        mod_names = _module_names_for_file(rel)
        if mod_names:
            rel_to_primary_mod[rel_str] = mod_names[-1]
        for name in mod_names:
            mod_to_rel[name] = rel_str

    # Direct file -> imported project files graph.
    direct_deps: dict[str, set[str]] = defaultdict(set)
    for path in py_files:
        rel_str = path.relative_to(root).as_posix()
        try:
            source = path.read_text(encoding="utf-8")
            tree = ast.parse(source, filename=rel_str)
        except (OSError, UnicodeDecodeError, SyntaxError):
            continue
        imported_names = _extract_imported_modules(tree, rel_to_primary_mod.get(rel_str))
        for imp in imported_names:
            if imp in mod_to_rel:
                direct_deps[rel_str].add(mod_to_rel[imp])
            else:
                # Try parent prefix (e.g. `from pkg.mod import func` -> `pkg.mod`).
                parts = imp.split(".")
                for i in range(len(parts) - 1, 0, -1):
                    prefix = ".".join(parts[:i])
                    if prefix in mod_to_rel:
                        direct_deps[rel_str].add(mod_to_rel[prefix])
                        break

    test_files = sorted({nodeid.split("::", 1)[0] for nodeid in collected_tests})
    # Include ancestor conftest.py files as implicit dependencies of each test file.
    importers_by_source: dict[str, set[str]] = defaultdict(set)

    for test_file in test_files:
        seeds: set[str] = {test_file}
        cur_dir = Path(test_file).parent
        while True:
            conftest_rel = (
                "conftest.py" if str(cur_dir) in {"", "."} else (cur_dir / "conftest.py").as_posix()
            )
            if (root / conftest_rel).is_file():
                seeds.add(conftest_rel)
            if str(cur_dir) in {"", "."} or cur_dir == cur_dir.parent:
                break
            cur_dir = cur_dir.parent

        visited: set[str] = set()
        queue: deque[str] = deque(seeds)
        while queue:
            current = queue.popleft()
            if current in visited:
                continue
            visited.add(current)
            for dep in direct_deps.get(current, ()):
                if dep != test_file:
                    importers_by_source[dep].add(test_file)
                if dep not in visited:
                    queue.append(dep)

    return {src: tuple(sorted(tests)) for src, tests in sorted(importers_by_source.items())}


def parse_trace_payload(
    payload: dict[str, Any],
) -> tuple[
    int,
    dict[str, str],
    tuple[str, ...],
    tuple[EnvReadEvent, ...],
    tuple[EnvWriteEvent, ...],
]:
    """Parse raw JSON trace payload emitted by ``untried._pytest_exec``."""
    exit_code = int(payload.get("exit_code", 1))
    test_outcomes = {str(k): str(v) for k, v in dict(payload.get("test_outcomes", {})).items()}
    collected = tuple(str(t) for t in payload.get("collected_tests", []))
    reads = tuple(EnvReadEvent.from_dict(item) for item in payload.get("reads", []))
    writes = tuple(EnvWriteEvent.from_dict(item) for item in payload.get("writes", []))
    return exit_code, test_outcomes, collected, reads, writes


def run_watch(
    project_root: Path,
    *,
    exclude_paths: Sequence[str] = (),
    pytest_args: Sequence[str] = (),
    python_executable: str | None = None,
    timeout_seconds: float | None = None,
    trace_output_path: Path | None = None,
) -> WatchResult:
    """Run pytest once under observation and return all recorded env reads/writes."""
    root = project_root.resolve()
    py_exe = python_executable or sys.executable

    started = time.monotonic()
    if trace_output_path is not None:
        trace_file = trace_output_path.resolve()
        result = _execute_watch_subprocess(
            exclude_paths=exclude_paths,
            root=root,
            py_exe=py_exe,
            pytest_args=pytest_args,
            trace_file=trace_file,
            timeout_seconds=timeout_seconds,
        )
    else:
        with tempfile.TemporaryDirectory(prefix="untried-watch-") as tmpdir:
            trace_file = Path(tmpdir) / "watch_trace.json"
            result = _execute_watch_subprocess(
                exclude_paths=exclude_paths,
                root=root,
                py_exe=py_exe,
                pytest_args=pytest_args,
                trace_file=trace_file,
                timeout_seconds=timeout_seconds,
            )

    duration = time.monotonic() - started
    exit_code, outcomes, collected, reads, writes = result
    module_importers = build_module_importers(root, collected)
    return WatchResult(
        pytest_exit_code=exit_code,
        test_outcomes=outcomes,
        collected_tests=collected,
        reads=reads,
        writes=writes,
        module_importers=module_importers,
        duration_seconds=duration,
    )


def _execute_watch_subprocess(
    *,
    exclude_paths: Sequence[str],
    root: Path,
    py_exe: str,
    pytest_args: Sequence[str],
    trace_file: Path,
    timeout_seconds: float | None,
) -> tuple[
    int,
    dict[str, str],
    tuple[str, ...],
    tuple[EnvReadEvent, ...],
    tuple[EnvWriteEvent, ...],
]:
    env = build_subprocess_env(root, trace_file, block_network=False)
    env["UNTRIED_EXCLUDE_PATHS"] = json.dumps(exclude_paths)
    cmd = [py_exe, "-m", "untried._pytest_exec", "-q", *pytest_args]
    completed = subprocess.run(
        cmd,
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout_seconds,
        check=False,
    )
    if not trace_file.is_file():
        return completed.returncode, {}, (), (), ()
    raw = json.loads(trace_file.read_text(encoding="utf-8"))
    return parse_trace_payload(raw)
