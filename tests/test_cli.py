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


def test_cli_excludes_helpers(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _write_project(
        tmp_path,
        {
            "app/testing.py": "import os\nMODE = os.getenv('HELPER_MODE', 'dev')\n",
            "test_app.py": "import app.testing\ndef test_helper():\n    assert app.testing.MODE\n",
        },
    )
    args = ["run", str(tmp_path), "--dry-run", "--format", "json"]
    assert main(args) == 0
    assert "HELPER_MODE" in capsys.readouterr().out
    assert main([*args, "--exclude", "app/testing.py", "--exclude", "unused"]) == 0
    assert "HELPER_MODE" not in capsys.readouterr().out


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
