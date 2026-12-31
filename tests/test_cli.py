from __future__ import annotations

import json
from pathlib import Path

import pytest

from untried.cli import main
from untried.models import RunReport


def _write_project(root: Path, files: dict[str, str]) -> None:
    for rel_path, content in files.items():
        path = root / rel_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")


def test_cli_run_and_report_text_and_json(tmp_path: Path, capsys: object) -> None:
    # Using pytest CaptureFixture via type annotation below would be cleaner;
    # keep helper simple and call main() directly.
    del capsys
    _write_project(
        tmp_path,
        {
            "app/billing.py": (
                "import os\n"
                "FEES = {'sandbox': 0}\n"
                "def fee() -> tuple[int, str]:\n"
                "    mode = os.getenv('PAYMENT_MODE', 'sandbox')\n"
                "    return FEES[mode], ('LIVE' if mode == 'live' else 'TEST')\n"
            ),
            "tests/test_billing.py": (
                "from app.billing import fee\ndef test_fee():\n    assert fee() == (0, 'TEST')\n"
            ),
        },
    )

    report_path = tmp_path / ".untried" / "last_run.json"
    exit_code = main(
        [
            "run",
            str(tmp_path),
            "--allow",
            "PAYMENT_MODE",
            "--format",
            "json",
            "--report-path",
            str(report_path),
        ]
    )
    assert exit_code == 1
    assert report_path.is_file()

    saved = RunReport.from_json(report_path.read_text(encoding="utf-8"))
    assert saved.summary.project_crashes == 1

    # `untried report` reads last_run.json without running tests.
    rep_exit = main(
        [
            "report",
            str(tmp_path),
            "--format",
            "text",
            "--report-path",
            str(report_path),
        ]
    )
    assert rep_exit == 0

    rep_fail_exit = main(
        [
            "report",
            str(tmp_path),
            "--format",
            "json",
            "--fail-on",
            "crash",
            "--report-path",
            str(report_path),
        ]
    )
    assert rep_fail_exit == 1


def test_cli_report_missing_file_exits_2(tmp_path: Path) -> None:
    exit_code = main(["report", str(tmp_path)])
    assert exit_code == 2


def test_cli_dry_run_skips_trials_and_outputs_valid_json(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _write_project(
        tmp_path,
        {
            "app/billing.py": (
                "import os\n"
                "FEES = {'sandbox': 0}\n"
                "def fee() -> tuple[int, str]:\n"
                "    mode = os.getenv('PAYMENT_MODE', 'sandbox')\n"
                "    return FEES[mode], ('LIVE' if mode == 'live' else 'TEST')\n"
            ),
            "tests/test_billing.py": (
                "from app.billing import fee\ndef test_fee():\n    assert fee() == (0, 'TEST')\n"
            ),
        },
    )

    exit_code = main(
        [
            "run",
            str(tmp_path),
            "--allow",
            "PAYMENT_MODE",
            "--dry-run",
            "--format",
            "json",
        ]
    )
    assert exit_code == 0
    captured = capsys.readouterr()
    parsed = json.loads(captured.out)
    assert parsed["planned_trial_runs"] == 1
    assert parsed["summary"]["executed_runs"] == 0


def test_trial_groups_keep_distinct_locations_and_expand_in_verbose_mode() -> None:
    from dataclasses import replace

    from untried.cli import _build_parser
    from untried.models import TrialResult
    from untried.report import _trial_lines

    first = TrialResult(
        "MODE",
        "live",
        "could_not_try",
        "test_one",
        "read",
        file="conftest.py",
        line=22,
        message="reset MODE",
    )
    second = replace(first, test_nodeid="test_two", duration_seconds=1.2)
    third = replace(first, test_nodeid="test_three", line=23)
    trials = (first, second, third)
    compact = "\n".join(_trial_lines(trials, verbose=False))
    assert compact.count("COULD NOT TRY") == 2
    assert "x2 tests" in compact and "conftest.py:22" in compact
    assert "test_one" not in compact and "test_three" in compact
    verbose = "\n".join(_trial_lines(trials, verbose=True))
    assert verbose.count("COULD NOT TRY") == 3
    assert "test_one" in verbose and "test_two" in verbose
    for command in ("run", "report"):
        assert _build_parser().parse_args([command, ".", "--verbose"]).verbose
