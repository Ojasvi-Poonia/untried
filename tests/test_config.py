from __future__ import annotations

from pathlib import Path

import pytest

from untried.config import ConfigError, load_config


def test_defaults_when_no_config_file(tmp_path: Path) -> None:
    cfg = load_config(tmp_path)
    assert cfg.project_root == tmp_path.resolve()
    assert cfg.safe_to_try == ()
    assert cfg.max_runs is None
    assert cfg.timeout_seconds == 60.0
    assert cfg.block_network is True
    assert cfg.fail_on == "crash"
    assert cfg.report_path == tmp_path.resolve() / ".untried" / "last_run.json"


def test_excluded_paths_combine_config_and_flags(tmp_path: Path) -> None:
    (tmp_path / ".untried.toml").write_text('exclude_paths = ["src/helpers"]\n')
    config = load_config(tmp_path, exclude_paths=["src/*/testing.py", "demo"])
    assert config.exclude_paths == ("src/helpers", "src/*/testing.py", "demo")


def test_loads_from_pyproject_toml(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text(
        """
[project]
name = "demo"

[tool.untried]
safe_to_try = ["PAYMENT_MODE", "STORAGE_BACKEND"]
max_runs = 10
timeout_seconds = 30
block_network = true
source_paths = ["src"]
pytest_args = ["-q"]
fail_on = "any-failure"
""".strip()
        + "\n",
        encoding="utf-8",
    )

    cfg = load_config(tmp_path)
    assert cfg.safe_to_try == ("PAYMENT_MODE", "STORAGE_BACKEND")
    assert cfg.max_runs == 10
    assert cfg.timeout_seconds == 30.0
    assert cfg.block_network is True
    assert cfg.source_paths == ("src",)
    assert cfg.pytest_args == ("-q",)
    assert cfg.fail_on == "any-failure"


def test_untried_toml_takes_precedence_over_pyproject(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text(
        '[tool.untried]\nsafe_to_try = ["FROM_PYPROJECT"]\n',
        encoding="utf-8",
    )
    (tmp_path / ".untried.toml").write_text(
        'safe_to_try = ["FROM_DOTFILE"]\nmax_runs = 3\n',
        encoding="utf-8",
    )

    cfg = load_config(tmp_path)
    assert cfg.safe_to_try == ("FROM_DOTFILE",)
    assert cfg.max_runs == 3


def test_cli_overrides_merge_and_override(tmp_path: Path) -> None:
    (tmp_path / ".untried.toml").write_text(
        'safe_to_try = ["A"]\nmax_runs = 10\nblock_network = true\n',
        encoding="utf-8",
    )
    cfg = load_config(
        tmp_path,
        allow_extra=["B", "A"],
        max_runs=2,
        block_network=False,
        fail_on="untried",
        pytest_args=["-k", "billing"],
    )
    assert cfg.safe_to_try == ("A", "B")
    assert cfg.max_runs == 2
    assert cfg.block_network is False
    assert cfg.fail_on == "untried"
    assert cfg.pytest_args == ("-k", "billing")


def test_invalid_config_values_raise_config_error(tmp_path: Path) -> None:
    (tmp_path / ".untried.toml").write_text('safe_to_try = "NOT_A_LIST"\n', encoding="utf-8")
    with pytest.raises(ConfigError):
        load_config(tmp_path)

    (tmp_path / ".untried.toml").write_text("max_runs = -1\n", encoding="utf-8")
    with pytest.raises(ConfigError):
        load_config(tmp_path)

    (tmp_path / ".untried.toml").write_text('fail_on = "bogus"\n', encoding="utf-8")
    with pytest.raises(ConfigError):
        load_config(tmp_path)


def test_explicit_missing_config_file_raises(tmp_path: Path) -> None:
    with pytest.raises(ConfigError):
        load_config(tmp_path, config_file=tmp_path / "missing.toml")
