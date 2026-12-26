"""Step 3 (Try): isolated per-value pytest re-runner with safety guards and classification."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import time
from collections import defaultdict
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

from untried import __version__
from untried.compare import analyze_project, compare_watch_and_static
from untried.config import UntriedConfig
from untried.models import (
    SCHEMA_VERSION,
    EnvWriteEvent,
    RunReport,
    RunSummary,
    SettingReport,
    TrialResult,
    TrialStatus,
)
from untried.watch import build_subprocess_env, run_watch


@dataclass(frozen=True)
class PlannedTrial:
    """One scheduled ``(setting, value)`` subprocess run."""

    setting: str
    value: str
    tests: tuple[str, ...]
    selection_reason: str


@dataclass(frozen=True)
class TrialPlan:
    """Complete execution plan shown to the user before Step 3 begins."""

    baseline_tests: tuple[str, ...]
    trials: tuple[PlannedTrial, ...]
    total_eligible_trials: int
    truncated_trials: int

    @property
    def trial_run_count(self) -> int:
        return len(self.trials)

    @property
    def baseline_run_count(self) -> int:
        return 1 if self.baseline_tests and self.trials else 0

    @property
    def setting_count(self) -> int:
        return len({t.setting for t in self.trials})


@dataclass(frozen=True)
class _SubprocessRunData:
    timed_out: bool
    exit_code: int
    test_outcomes: dict[str, str]
    writes: tuple[EnvWriteEvent, ...]
    failure_details: dict[str, dict[str, Any]]
    collection_errors: tuple[dict[str, Any], ...]
    duration_seconds: float


def build_trial_plan(
    settings: Sequence[SettingReport],
    *,
    max_runs: int | None = None,
) -> TrialPlan:
    """Compute the deterministic list of trial runs and baseline checks."""
    eligible: list[PlannedTrial] = []
    for setting in settings:
        if (
            setting.sensitive
            or setting.skipped_reason is not None
            or not setting.safe_to_try
            or not setting.domain_known
            or not setting.untried_values
            or not setting.reader_tests
        ):
            continue
        reason = setting.selection_reason or "direct_test_read"
        for value in setting.untried_values:
            eligible.append(
                PlannedTrial(
                    setting=setting.name,
                    value=value,
                    tests=setting.reader_tests,
                    selection_reason=reason,
                )
            )

    total_eligible = len(eligible)
    if max_runs is not None:
        scheduled = eligible[:max_runs]
        truncated = max(0, total_eligible - len(scheduled))
    else:
        scheduled = eligible
        truncated = 0

    baseline_seen: set[str] = set()
    baseline_list: list[str] = []
    for trial in scheduled:
        for nodeid in trial.tests:
            if nodeid not in baseline_seen:
                baseline_seen.add(nodeid)
                baseline_list.append(nodeid)

    return TrialPlan(
        baseline_tests=tuple(baseline_list),
        trials=tuple(scheduled),
        total_eligible_trials=total_eligible,
        truncated_trials=truncated,
    )


def _run_isolated_pytest(
    *,
    project_root: Path,
    py_exe: str,
    nodeids: Sequence[str],
    extra_env: dict[str, str] | None,
    block_network: bool,
    timeout_seconds: float,
) -> _SubprocessRunData:
    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="untried-try-") as tmpdir:
        trace_file = Path(tmpdir) / "trial_trace.json"
        env = build_subprocess_env(
            project_root,
            trace_file,
            extra_env=extra_env,
            block_network=block_network,
        )
        cmd = [py_exe, "-m", "untried._pytest_exec", "-q", "--no-header", *nodeids]
        try:
            completed = subprocess.run(
                cmd,
                cwd=project_root,
                env=env,
                capture_output=True,
                text=True,
                timeout=timeout_seconds,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return _SubprocessRunData(
                timed_out=True,
                exit_code=124,
                test_outcomes={},
                writes=(),
                failure_details={},
                collection_errors=(),
                duration_seconds=time.monotonic() - started,
            )

        duration = time.monotonic() - started
        if not trace_file.is_file():
            return _SubprocessRunData(
                timed_out=False,
                exit_code=completed.returncode,
                test_outcomes={},
                writes=(),
                failure_details={},
                collection_errors=(),
                duration_seconds=duration,
            )

        payload = json.loads(trace_file.read_text(encoding="utf-8"))
        writes = tuple(EnvWriteEvent.from_dict(item) for item in payload.get("writes", []))
        return _SubprocessRunData(
            timed_out=False,
            exit_code=int(payload.get("exit_code", completed.returncode)),
            test_outcomes={
                str(k): str(v) for k, v in dict(payload.get("test_outcomes", {})).items()
            },
            writes=writes,
            failure_details=dict(payload.get("failure_details", {})),
            collection_errors=tuple(dict(item) for item in payload.get("collection_errors", [])),
            duration_seconds=duration,
        )


def _classify_trial_outcomes(
    trial: PlannedTrial,
    run_data: _SubprocessRunData,
    flaky_baseline_tests: set[str],
) -> list[TrialResult]:
    results: list[TrialResult] = []

    if run_data.timed_out:
        for nodeid in trial.tests:
            results.append(
                TrialResult(
                    setting=trial.setting,
                    value=trial.value,
                    status="timeout",
                    test_nodeid=nodeid,
                    selection_reason=trial.selection_reason,
                    message=f"subprocess timed out after {run_data.duration_seconds:.1f}s",
                    duration_seconds=run_data.duration_seconds,
                )
            )
        return results

    # Import-time / collection errors (e.g. crash at module load with new env value).
    if run_data.collection_errors:
        for err in run_data.collection_errors:
            exc_type = err.get("exception_type")
            status: TrialStatus = (
                "network_blocked"
                if exc_type == "UntriedNetworkBlockedError"
                else "collection_error"
            )
            results.append(
                TrialResult(
                    setting=trial.setting,
                    value=trial.value,
                    status=status,
                    test_nodeid=str(err.get("nodeid")) if err.get("nodeid") else None,
                    selection_reason=trial.selection_reason,
                    file=str(err["file"]) if err.get("file") else None,
                    line=int(err["line"]) if err.get("line") is not None else None,
                    exception_type=str(exc_type) if exc_type else None,
                    message=str(err.get("message", "")),
                    duration_seconds=run_data.duration_seconds,
                )
            )
        return results

    writes_by_test: dict[str, list[EnvWriteEvent]] = defaultdict(list)
    for write in run_data.writes:
        if (
            write.name == trial.setting
            and write.test_nodeid is not None
            and write.phase in {"setup", "call"}
        ):
            writes_by_test[write.test_nodeid].append(write)

    for nodeid in trial.tests:
        if nodeid in flaky_baseline_tests:
            results.append(
                TrialResult(
                    setting=trial.setting,
                    value=trial.value,
                    status="flaky_baseline",
                    test_nodeid=nodeid,
                    selection_reason=trial.selection_reason,
                    message="baseline re-run with original value failed; new value not blamed",
                    duration_seconds=run_data.duration_seconds,
                )
            )
            continue

        outcome = run_data.test_outcomes.get(nodeid)
        test_writes = writes_by_test.get(nodeid, [])

        # If the test mutated this setting during setup/call, our injected untried
        # value was masked by the test itself.
        if test_writes:
            first_write = test_writes[0]
            verb = "cleared" if first_write.action in {"delete", "pop"} else "set"
            loc_suffix = f" at {first_write.file}:{first_write.line}" if first_write.line else ""
            results.append(
                TrialResult(
                    setting=trial.setting,
                    value=trial.value,
                    status="could_not_try",
                    test_nodeid=nodeid,
                    selection_reason=trial.selection_reason,
                    file=first_write.file if first_write.file != "<unknown>" else None,
                    line=first_write.line or None,
                    message=f"test {verb} {trial.setting} itself{loc_suffix}",
                    duration_seconds=run_data.duration_seconds,
                )
            )
            continue

        if outcome in {"failed", "error"} or nodeid in run_data.failure_details:
            detail = run_data.failure_details.get(nodeid, {})
            origin = str(detail.get("origin", "project_crash"))
            mapped_status: TrialStatus
            if origin in {"network_blocked", "test_assertion", "project_crash"}:
                mapped_status = cast(TrialStatus, origin)
            else:
                mapped_status = "project_crash"

            raw_file = detail.get("file")
            raw_line = detail.get("line")
            raw_exc = detail.get("exception_type")
            results.append(
                TrialResult(
                    setting=trial.setting,
                    value=trial.value,
                    status=mapped_status,
                    test_nodeid=nodeid,
                    selection_reason=trial.selection_reason,
                    file=str(raw_file) if raw_file else None,
                    line=int(raw_line) if raw_line is not None else None,
                    exception_type=str(raw_exc) if raw_exc else None,
                    message=str(detail.get("message", "")),
                    duration_seconds=run_data.duration_seconds,
                )
            )
            continue

        results.append(
            TrialResult(
                setting=trial.setting,
                value=trial.value,
                status="passed",
                test_nodeid=nodeid,
                selection_reason=trial.selection_reason,
                duration_seconds=run_data.duration_seconds,
            )
        )

    return results


def execute_trials(
    settings: Sequence[SettingReport],
    config: UntriedConfig,
    *,
    python_executable: str | None = None,
    dry_run: bool = False,
    on_plan: Callable[[TrialPlan], None] | None = None,
) -> tuple[list[SettingReport], TrialPlan, int]:
    """Execute Step 3 (Try) for all eligible safe_to_try settings."""
    plan = build_trial_plan(settings, max_runs=config.max_runs)
    if on_plan is not None:
        on_plan(plan)

    if dry_run or not plan.trials:
        return list(settings), plan, 0

    py_exe = python_executable or sys.executable

    # Baseline verification with original environment before blaming any new value.
    flaky_baseline_reasons: dict[str, str] = {}
    if plan.baseline_tests:
        baseline_run = _run_isolated_pytest(
            project_root=config.project_root,
            py_exe=py_exe,
            nodeids=plan.baseline_tests,
            extra_env=None,
            block_network=config.block_network,
            timeout_seconds=config.timeout_seconds,
        )
        if baseline_run.timed_out:
            for nodeid in plan.baseline_tests:
                flaky_baseline_reasons[nodeid] = (
                    "baseline re-run with original value timed out; new value not blamed"
                )
        elif baseline_run.collection_errors:
            for nodeid in plan.baseline_tests:
                flaky_baseline_reasons[nodeid] = (
                    "baseline collection with original value failed; new value not blamed"
                )
        else:
            for nodeid in plan.baseline_tests:
                outcome = baseline_run.test_outcomes.get(nodeid)
                if outcome not in {"passed", "skipped"}:
                    detail = baseline_run.failure_details.get(nodeid, {})
                    if detail.get("origin") == "network_blocked":
                        flaky_baseline_reasons[nodeid] = (
                            "baseline re-run with original value hit network guard; "
                            "new value not blamed"
                        )
                    else:
                        flaky_baseline_reasons[nodeid] = (
                            "baseline re-run with original value failed; new value not blamed"
                        )

    flaky_baseline_tests = set(flaky_baseline_reasons.keys())
    trials_by_setting: dict[str, list[TrialResult]] = defaultdict(list)
    executed_runs = 0

    for trial in plan.trials:
        runnable_tests = [t for t in trial.tests if t not in flaky_baseline_tests]
        if not runnable_tests:
            for nodeid in trial.tests:
                trials_by_setting[trial.setting].append(
                    TrialResult(
                        setting=trial.setting,
                        value=trial.value,
                        status="flaky_baseline",
                        test_nodeid=nodeid,
                        selection_reason=trial.selection_reason,
                        message=flaky_baseline_reasons[nodeid],
                    )
                )
            continue

        executed_runs += 1
        run_data = _run_isolated_pytest(
            project_root=config.project_root,
            py_exe=py_exe,
            nodeids=runnable_tests,
            extra_env={trial.setting: trial.value},
            block_network=config.block_network,
            timeout_seconds=config.timeout_seconds,
        )
        # Emit results for flaky tests + runnable tests in original order.
        classified = _classify_trial_outcomes(trial, run_data, flaky_baseline_tests)
        trials_by_setting[trial.setting].extend(classified)

    scheduled_pairs = {(t.setting, t.value) for t in plan.trials}
    updated: list[SettingReport] = []
    for setting in settings:
        setting_trials = tuple(trials_by_setting.get(setting.name, ()))
        skipped_reason = setting.skipped_reason
        if (
            skipped_reason is None
            and setting.safe_to_try
            and not setting.sensitive
            and setting.untried_values
            and any((setting.name, v) not in scheduled_pairs for v in setting.untried_values)
        ):
            skipped_reason = f"partially truncated by --max-runs={config.max_runs}"
        updated.append(
            replace(
                setting,
                trials=setting_trials,
                skipped_reason=skipped_reason,
            )
        )

    return updated, plan, executed_runs


def run_pipeline(
    config: UntriedConfig,
    *,
    only: Sequence[str] | None = None,
    python_executable: str | None = None,
    dry_run: bool = False,
    on_plan: Callable[[TrialPlan], None] | None = None,
) -> RunReport:
    """Run the full Watch -> Compare -> Try pipeline and return a RunReport."""
    watch_result = run_watch(
        config.project_root,
        pytest_args=config.pytest_args,
        python_executable=python_executable,
        timeout_seconds=max(config.timeout_seconds * 4, 120.0),
    )
    static_domains = analyze_project(
        config.project_root,
        source_paths=config.source_paths,
    )
    compared = compare_watch_and_static(
        watch_result,
        static_domains,
        safe_to_try=config.safe_to_try,
        ignore_vars=config.ignore_vars,
    )
    if only:
        selected = set(only)
        compared = [
            replace(setting, skipped_reason="excluded by --only")
            if setting.name not in selected and setting.skipped_reason is None
            else setting
            for setting in compared
        ]
    final_settings, plan, executed_runs = execute_trials(
        compared,
        config,
        python_executable=python_executable,
        dry_run=dry_run,
        on_plan=on_plan,
    )

    settings_tuple = tuple(final_settings)
    summary = RunSummary.from_settings(
        settings_tuple,
        planned_runs=plan.trial_run_count,
        executed_runs=executed_runs,
    )
    watch_failed = sum(
        1 for outcome in watch_result.test_outcomes.values() if outcome in {"failed", "error"}
    )
    return RunReport(
        schema_version=SCHEMA_VERSION,
        tool_version=__version__,
        project_root=str(config.project_root),
        timestamp_utc=datetime.now(tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        watch_exit_code=watch_result.pytest_exit_code,
        watch_test_count=len(watch_result.collected_tests),
        watch_failed_count=watch_failed,
        safe_to_try=config.safe_to_try,
        block_network=config.block_network,
        max_runs=config.max_runs,
        planned_trial_runs=plan.trial_run_count,
        planned_baseline_runs=plan.baseline_run_count,
        settings=settings_tuple,
        summary=summary,
    )
