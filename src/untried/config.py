"""Configuration loading for untried from .untried.toml, pyproject.toml, and CLI flags."""

from __future__ import annotations

import tomllib
from collections.abc import Sequence
from dataclasses import dataclass
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Any, Literal, cast

FailOnPolicy = Literal["crash", "any-failure", "untried", "none"]
_VALID_FAIL_ON: frozenset[str] = frozenset({"crash", "any-failure", "untried", "none"})


def path_excluded(path: str, patterns: Sequence[str]) -> bool:
    """Match project-relative POSIX paths or whole directory prefixes."""
    return any(
        fnmatchcase(path, pattern) or path.startswith(pattern.rstrip("/") + "/")
        for pattern in patterns
    )


class ConfigError(ValueError):
    """Raised when untried configuration cannot be read or fails validation."""


@dataclass(frozen=True)
class UntriedConfig:
    """Resolved runtime configuration for an ``untried`` invocation."""

    project_root: Path
    safe_to_try: tuple[str, ...] = ()
    max_runs: int | None = None
    timeout_seconds: float = 60.0
    block_network: bool = True
    source_paths: tuple[str, ...] = ()
    ignore_vars: tuple[str, ...] = ()
    pytest_args: tuple[str, ...] = ()
    fail_on: FailOnPolicy = "crash"
    report_path: Path = Path(".untried/last_run.json")
    exclude_paths: tuple[str, ...] = ()


def _read_toml_table(path: Path, *, nested_tool_table: bool) -> dict[str, Any]:
    try:
        raw_bytes = path.read_bytes()
    except OSError as exc:
        raise ConfigError(f"Could not read config file {path}: {exc}") from exc
    try:
        parsed = tomllib.loads(raw_bytes.decode("utf-8"))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise ConfigError(f"Invalid TOML in {path}: {exc}") from exc

    if not nested_tool_table:
        return dict(parsed)
    tool_section = parsed.get("tool")
    if not isinstance(tool_section, dict):
        return {}
    untried_section = tool_section.get("untried")
    if untried_section is None:
        return {}
    if not isinstance(untried_section, dict):
        raise ConfigError(f"[tool.untried] in {path} must be a TOML table")
    return dict(untried_section)


def _expect_str_list(data: dict[str, Any], key: str) -> tuple[str, ...]:
    raw = data.get(key)
    if raw is None:
        return ()
    if not isinstance(raw, list) or not all(isinstance(item, str) for item in raw):
        raise ConfigError(f"Configuration key '{key}' must be a list of strings")
    return tuple(raw)


def _dedupe_preserving_order(items: Sequence[str]) -> tuple[str, ...]:
    seen: set[str] = set()
    result: list[str] = []
    for item in items:
        if item not in seen:
            seen.add(item)
            result.append(item)
    return tuple(result)


def load_config(
    project_root: Path,
    *,
    config_file: Path | None = None,
    allow_extra: Sequence[str] = (),
    exclude_paths: Sequence[str] = (),
    max_runs: int | None = None,
    timeout_seconds: float | None = None,
    block_network: bool | None = None,
    fail_on: FailOnPolicy | None = None,
    pytest_args: Sequence[str] = (),
    report_path: Path | None = None,
) -> UntriedConfig:
    """Load and validate configuration from files and CLI overrides."""
    root = project_root.resolve()
    table: dict[str, Any] = {}

    if config_file is not None:
        cfg_path = config_file if config_file.is_absolute() else (root / config_file)
        if not cfg_path.is_file():
            raise ConfigError(f"Config file not found: {cfg_path}")
        is_pyproject = cfg_path.name == "pyproject.toml"
        table = _read_toml_table(cfg_path, nested_tool_table=is_pyproject)
    else:
        dotfile = root / ".untried.toml"
        pyproject = root / "pyproject.toml"
        if dotfile.is_file():
            table = _read_toml_table(dotfile, nested_tool_table=False)
        elif pyproject.is_file():
            table = _read_toml_table(pyproject, nested_tool_table=True)

    file_safe = _expect_str_list(table, "safe_to_try")
    merged_safe = _dedupe_preserving_order([*file_safe, *allow_extra])

    raw_max_runs = table.get("max_runs") if max_runs is None else max_runs
    resolved_max_runs: int | None
    if raw_max_runs is None:
        resolved_max_runs = None
    elif isinstance(raw_max_runs, bool) or not isinstance(raw_max_runs, int) or raw_max_runs < 0:
        raise ConfigError("Configuration key 'max_runs' must be a non-negative integer")
    else:
        resolved_max_runs = raw_max_runs

    raw_timeout = table.get("timeout_seconds", 60.0) if timeout_seconds is None else timeout_seconds
    if (
        isinstance(raw_timeout, bool)
        or not isinstance(raw_timeout, (int, float))
        or float(raw_timeout) <= 0
    ):
        raise ConfigError("Configuration key 'timeout_seconds' must be a positive number")
    resolved_timeout = float(raw_timeout)

    raw_block = table.get("block_network", True) if block_network is None else block_network
    if not isinstance(raw_block, bool):
        raise ConfigError("Configuration key 'block_network' must be a boolean")

    raw_fail_on = table.get("fail_on", "crash") if fail_on is None else fail_on
    if not isinstance(raw_fail_on, str) or raw_fail_on not in _VALID_FAIL_ON:
        valid_str = ", ".join(sorted(_VALID_FAIL_ON))
        raise ConfigError(f"Configuration key 'fail_on' must be one of: {valid_str}")
    resolved_fail_on = cast(FailOnPolicy, raw_fail_on)

    source_paths = _expect_str_list(table, "source_paths")
    ignore_vars = _expect_str_list(table, "ignore_vars")
    file_pytest_args = _expect_str_list(table, "pytest_args")
    resolved_pytest_args = tuple(pytest_args) if pytest_args else file_pytest_args

    if report_path is not None:
        resolved_report_path = report_path if report_path.is_absolute() else (root / report_path)
    else:
        raw_report = table.get("report_path")
        if raw_report is None:
            resolved_report_path = root / ".untried" / "last_run.json"
        elif isinstance(raw_report, str):
            p = Path(raw_report)
            resolved_report_path = p if p.is_absolute() else (root / p)
        else:
            raise ConfigError("Configuration key 'report_path' must be a string path")

    return UntriedConfig(
        project_root=root,
        safe_to_try=merged_safe,
        max_runs=resolved_max_runs,
        timeout_seconds=resolved_timeout,
        block_network=raw_block,
        source_paths=source_paths,
        ignore_vars=ignore_vars,
        exclude_paths=(*_expect_str_list(table, "exclude_paths"), *exclude_paths),
        pytest_args=resolved_pytest_args,
        fail_on=resolved_fail_on,
        report_path=resolved_report_path,
    )
