"""Formatting, persistence, and CI exit codes for untried reports."""

from __future__ import annotations

import json
from pathlib import Path

from untried.config import FailOnPolicy
from untried.models import RunReport, SettingReport, TrialResult, TrialStatus


class ReportError(RuntimeError):
    """Raised when a saved report cannot be loaded or parsed."""


_STATUS_LABELS: dict[TrialStatus, str] = {
    "passed": "PASSED",
    "project_crash": "CRASH IN PROJECT CODE",
    "collection_error": "CRASH AT IMPORT/COLLECTION",
    "test_assertion": "TEST ASSERTION FAILED",
    "could_not_try": "COULD NOT TRY",
    "flaky_baseline": "FLAKY BASELINE (not blamed)",
    "network_blocked": "NETWORK BLOCKED",
    "timeout": "TIMED OUT",
}


def save_report(report: RunReport, path: Path) -> None:
    """Persist a redacted ``RunReport`` as JSON."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(report.to_json(), encoding="utf-8")


def load_report(path: Path) -> RunReport:
    """Load a previously saved ``RunReport`` from disk."""
    if not path.is_file():
        raise ReportError(f"No saved report found at {path}. Run `untried run` first.")
    try:
        raw = path.read_text(encoding="utf-8")
        return RunReport.from_json(raw)
    except (OSError, json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
        raise ReportError(f"Could not read report at {path}: {exc}") from exc


def compute_exit_code(report: RunReport, fail_on: FailOnPolicy) -> int:
    """Compute CI exit code from report findings and ``--fail-on`` policy."""
    match fail_on:
        case "none":
            return 0
        case "crash":
            return 1 if report.summary.project_crashes > 0 else 0
        case "any-failure":
            return 1 if (report.summary.project_crashes + report.summary.test_assertions) > 0 else 0
        case "untried":
            return 1 if report.summary.settings_with_untried > 0 else 0


def _setting_tags(setting: SettingReport) -> str:
    tags: list[str] = []
    if setting.sensitive:
        tags.append("blocked: sensitive")
    elif setting.safe_to_try:
        tags.append("safe to try")
    else:
        tags.append("not in safe_to_try")
    if setting.import_time:
        tags.append("import-time")
    return "[" + ", ".join(tags) + "]"


def _format_trial_lines(trial: TrialResult, count: int = 1) -> list[str]:
    label = _STATUS_LABELS[trial.status]
    detail_parts: list[str] = []
    if trial.exception_type:
        if trial.message:
            detail_parts.append(f"{trial.exception_type}: {trial.message}")
        else:
            detail_parts.append(trial.exception_type)
    elif trial.message:
        detail_parts.append(trial.message)

    detail = f" ({detail_parts[0]})" if detail_parts else ""
    lines = [f"    {trial.value} -> {label}{detail}"]

    if count > 1:
        lines[0] += f" (x{count} tests)"

    loc_bits: list[str] = []
    if trial.file:
        loc_str = f"{trial.file}:{trial.line}" if trial.line else trial.file
        loc_bits.append(f"at {loc_str}")
    if count == 1 and trial.test_nodeid:
        loc_bits.append(f"in {trial.test_nodeid}")
    if loc_bits:
        lines.append(f"      {' '.join(loc_bits)}")
    return lines


def _trial_lines(trials: tuple[TrialResult, ...], *, verbose: bool) -> list[str]:
    if verbose:
        return [line for trial in trials for line in _format_trial_lines(trial)]

    groups: dict[tuple[str, str, str | None, int | None, str | None, str], list[TrialResult]] = {}
    for t in trials:
        key = (t.value, t.status, t.file, t.line, t.exception_type, t.message)
        groups.setdefault(key, []).append(t)
    return [line for group in groups.values() for line in _format_trial_lines(group[0], len(group))]


def format_text_report(report: RunReport, *, verbose: bool = False) -> str:
    """Render a concise, human-readable terminal report."""
    s = report.summary
    lines: list[str] = [
        f"untried v{report.tool_version} — {s.settings_observed} setting(s) observed, "
        f"{s.settings_with_untried} with untried value(s)",
        f"Watch: {report.watch_test_count} test(s) collected, "
        f"{report.watch_failed_count} failed (pytest exit code {report.watch_exit_code})",
    ]

    if not report.settings:
        lines.append("")
        lines.append("No environment-variable settings were observed in project source files.")
        return "\n".join(lines) + "\n"

    for setting in report.settings:
        lines.append("")
        lines.append(f"{setting.name}  {_setting_tags(setting)}")

        if setting.read_locations:
            locs = ", ".join(f"{loc.file}:{loc.line}" for loc in setting.read_locations[:4])
            if len(setting.read_locations) > 4:
                locs += f" (+{len(setting.read_locations) - 4} more)"
            if setting.import_time and setting.selection_reason:
                lines.append(f"  Read at:     {locs} ({setting.selection_reason})")
            elif setting.reader_tests:
                tests_preview = ", ".join(setting.reader_tests[:3])
                if len(setting.reader_tests) > 3:
                    tests_preview += f" (+{len(setting.reader_tests) - 3} more)"
                lines.append(f"  Read at:     {locs} ({tests_preview})")
            else:
                lines.append(f"  Read at:     {locs}")

        tried_str = ", ".join(setting.observed_values) if setting.observed_values else "<unset>"
        lines.append(f"  Tried:       {tried_str}")

        if setting.sensitive:
            reason = setting.sensitivity_reason or "sensitive"
            lines.append(f"  Untried:     not analyzed ({reason})")
        elif not setting.domain_known:
            lines.append("  Untried:     unknown")
        elif setting.untried_values:
            lines.append(f"  Untried:     {', '.join(setting.untried_values)}")
        else:
            lines.append("  Untried:     none")

        if setting.trials:
            lines.append("  Trial results:")
            lines.extend(_trial_lines(setting.trials, verbose=verbose))
        elif setting.skipped_reason and not setting.sensitive:
            lines.append(f"  Note:        {setting.skipped_reason}")

    lines.append("")
    lines.append(
        "Summary: "
        f"{s.executed_runs}/{s.planned_runs} trial run(s) executed | "
        f"crashes in project code: {s.project_crashes} | "
        f"test assertions failed: {s.test_assertions} | "
        f"could not try: {s.could_not_try} | "
        f"flaky baseline: {s.flaky_baseline} | "
        f"network blocked: {s.network_blocked} | "
        f"passed: {s.passed_trials}"
    )
    return "\n".join(lines) + "\n"


def format_json_report(report: RunReport) -> str:
    """Render the report as formatted JSON."""
    return report.to_json()
