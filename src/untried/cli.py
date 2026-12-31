"""Command-line interface for ``untried``."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import cast

from untried import __version__
from untried.config import ConfigError, FailOnPolicy, load_config
from untried.report import (
    ReportError,
    compute_exit_code,
    format_json_report,
    format_text_report,
    load_report,
    save_report,
)
from untried.runner import TrialPlan, run_pipeline

_FAIL_ON_CHOICES: tuple[str, ...] = ("crash", "any-failure", "untried", "none")


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="untried",
        description="Find environment-variable configuration values your pytest suite has never "
        "tried, and safely try them.",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"untried {__version__}",
    )

    subparsers = parser.add_subparsers(dest="command", required=True)

    run_p = subparsers.add_parser(
        "run",
        help="Run Watch, Compare, and Try on a Python project.",
    )
    run_p.add_argument(
        "path",
        nargs="?",
        default=".",
        help="Project root directory (default: current directory).",
    )
    run_p.add_argument(
        "--config",
        type=Path,
        default=None,
        help="Path to .untried.toml or pyproject.toml.",
    )
    run_p.add_argument(
        "--allow",
        action="append",
        default=[],
        metavar="VAR",
        help="Mark an environment variable as safe to try (repeatable).",
    )
    run_p.add_argument(
        "--max-runs",
        type=int,
        default=None,
        help="Maximum number of trial subprocess runs to execute.",
    )
    run_p.add_argument(
        "--timeout",
        type=float,
        default=None,
        help="Per-subprocess timeout in seconds (default: 60).",
    )
    run_p.add_argument(
        "--allow-network",
        action="store_true",
        help="Disable default Python-level IPv4/IPv6 network blocking during trials.",
    )
    run_p.add_argument(
        "--dry-run",
        action="store_true",
        help="Run Watch and Compare and show planned trial count without executing trials.",
    )
    run_p.add_argument(
        "--verbose", action="store_true", help="Show each trial separately in text output."
    )
    run_p.add_argument(
        "--format",
        choices=("text", "json"),
        default="text",
        dest="output_format",
        help="Output format (default: text).",
    )
    run_p.add_argument(
        "--fail-on",
        choices=_FAIL_ON_CHOICES,
        default=None,
        help="Exit with code 1 on matching outcomes (default: crash).",
    )
    run_p.add_argument(
        "--python",
        default=None,
        dest="python_executable",
        help="Python executable to run target pytest under.",
    )
    run_p.add_argument(
        "--report-path",
        type=Path,
        default=None,
        help="Path to write last-run JSON report (default: .untried/last_run.json).",
    )

    rep_p = subparsers.add_parser(
        "report",
        help="Display the last saved run report without re-running tests.",
    )
    rep_p.add_argument(
        "path",
        nargs="?",
        default=".",
        help="Project root directory (default: current directory).",
    )
    rep_p.add_argument(
        "--report-path",
        type=Path,
        default=None,
        help="Path to saved report JSON (default: <path>/.untried/last_run.json).",
    )
    rep_p.add_argument(
        "--verbose", action="store_true", help="Show each trial separately in text output."
    )
    rep_p.add_argument(
        "--format",
        choices=("text", "json"),
        default="text",
        dest="output_format",
        help="Output format (default: text).",
    )
    rep_p.add_argument(
        "--fail-on",
        choices=_FAIL_ON_CHOICES,
        default="none",
        help="Exit with code 1 on matching outcomes (default: none).",
    )

    return parser


def _split_pytest_args(raw_argv: list[str]) -> tuple[list[str], list[str]]:
    if "--" in raw_argv:
        sep = raw_argv.index("--")
        return raw_argv[:sep], raw_argv[sep + 1 :]
    return raw_argv, []


def _announce_plan(plan: TrialPlan, *, dry_run: bool) -> None:
    if plan.trial_run_count == 0:
        sys.stderr.write("Planning 0 trial runs (nothing eligible in safe_to_try).\n")
        return
    base_part = f" (plus {plan.baseline_run_count} baseline run)" if plan.baseline_run_count else ""
    cap_part = (
        f", capped from {plan.total_eligible_trials} eligible" if plan.truncated_trials else ""
    )
    mode_suffix = " [dry-run: not executing]" if dry_run else ""
    sys.stderr.write(
        f"Planning {plan.trial_run_count} trial run(s){base_part} "
        f"across {plan.setting_count} safe setting(s){cap_part}...{mode_suffix}\n"
    )


def main(argv: Sequence[str] | None = None) -> int:
    """Entry point for the ``untried`` CLI."""
    parser = _build_parser()
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    cli_argv, extra_pytest_args = _split_pytest_args(raw_argv)
    try:
        ns = parser.parse_args(cli_argv)
    except SystemExit as exc:
        return int(exc.code) if isinstance(exc.code, int) else 2

    if ns.command == "report":
        root = Path(ns.path).resolve()
        rep_path = (
            ns.report_path
            if ns.report_path is not None and ns.report_path.is_absolute()
            else (
                root / ns.report_path
                if ns.report_path is not None
                else root / ".untried" / "last_run.json"
            )
        )
        try:
            report = load_report(rep_path)
        except ReportError as exc:
            sys.stderr.write(f"untried: {exc}\n")
            return 2

        rendered = (
            format_json_report(report)
            if ns.output_format == "json"
            else format_text_report(report, verbose=ns.verbose)
        )
        sys.stdout.write(rendered)
        return compute_exit_code(report, cast(FailOnPolicy, ns.fail_on))

    if ns.command == "run":
        root = Path(ns.path).resolve()
        if not root.is_dir():
            sys.stderr.write(f"untried: project path is not a directory: {root}\n")
            return 2

        try:
            config = load_config(
                root,
                config_file=ns.config,
                allow_extra=list(ns.allow),
                max_runs=ns.max_runs,
                timeout_seconds=ns.timeout,
                block_network=False if ns.allow_network else None,
                fail_on=cast(FailOnPolicy, ns.fail_on) if ns.fail_on is not None else None,
                pytest_args=extra_pytest_args,
                report_path=ns.report_path,
            )
        except ConfigError as exc:
            sys.stderr.write(f"untried: {exc}\n")
            return 2

        def _on_plan(plan: TrialPlan) -> None:
            _announce_plan(plan, dry_run=bool(ns.dry_run))

        report = run_pipeline(
            config,
            python_executable=ns.python_executable,
            dry_run=bool(ns.dry_run),
            on_plan=_on_plan,
        )
        save_report(report, config.report_path)

        rendered = (
            format_json_report(report)
            if ns.output_format == "json"
            else format_text_report(report, verbose=ns.verbose)
        )
        sys.stdout.write(rendered)
        return compute_exit_code(report, config.fail_on)

    return 2
