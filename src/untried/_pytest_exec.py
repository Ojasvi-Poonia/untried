"""Subprocess entrypoint that installs runtime hooks before executing pytest."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from untried._runtime import RuntimeState, install_runtime_hooks


def _write_trace(output_path: Path, state: RuntimeState, exit_code: int) -> None:
    payload = {
        "exit_code": exit_code,
        "collected_tests": state.collected_tests,
        "test_outcomes": state.test_outcomes,
        "reads": state.reads,
        "writes": state.writes,
        "failure_details": state.failure_details,
        "collection_errors": state.collection_errors,
    }
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    raw_root = os.environ.get("UNTRIED_PROJECT_ROOT")
    raw_out = os.environ.get("UNTRIED_TRACE_OUT")
    block_network = os.environ.get("UNTRIED_BLOCK_NETWORK") == "1"

    if not raw_root or not raw_out:
        sys.stderr.write(
            "untried._pytest_exec requires UNTRIED_PROJECT_ROOT and UNTRIED_TRACE_OUT\n"
        )
        return 2

    project_root = Path(raw_root).resolve()
    output_path = Path(raw_out).resolve()

    # Match `python -m pytest` sys.path behavior where cwd is importable.
    cwd_str = str(project_root)
    if cwd_str not in sys.path:
        sys.path.insert(0, cwd_str)

    if block_network:
        from untried.network import install_network_guard

        install_network_guard()

    excluded = json.loads(os.environ.pop("UNTRIED_EXCLUDE_PATHS", "[]"))
    state = install_runtime_hooks(project_root)
    state.exclude_paths = tuple(excluded)

    import pytest

    from untried.plugin import UntriedPytestPlugin

    plugin = UntriedPytestPlugin(state)
    pytest_args = list(sys.argv[1:] if argv is None else argv)
    exit_code = int(pytest.main(pytest_args, plugins=[plugin]))
    _write_trace(output_path, state, exit_code)
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
