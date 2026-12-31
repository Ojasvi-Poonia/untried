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


def test_only_filters_planned_trials(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _write_project(
        tmp_path,
        {
            "app/modes.py": (
                "import os\n"
                "def enabled():\n"
                "    a = os.getenv('FIRST_MODE', 'off')\n"
                "    b = os.getenv('SECOND_MODE', 'off')\n"
                "    c = os.getenv('THIRD_MODE', 'off')\n"
                "    return a == 'on' or b == 'on' or c == 'on'\n"
            ),
            "tests/test_modes.py": (
                "from app.modes import enabled\ndef test_mode():\n    assert not enabled()\n"
            ),
        },
    )
    args = ["run", str(tmp_path), "--dry-run", "--format", "json"]
    for name in ("FIRST_MODE", "SECOND_MODE", "THIRD_MODE"):
        args.extend(["--allow", name])
    assert main([*args, "--only", "SECOND_MODE", "--only", "THIRD_MODE"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["planned_trial_runs"] == 2
    assert len(result["settings"]) == 3
