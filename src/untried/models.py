"""Core immutable data models shared across Watch, Compare, Try, and Report."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Literal, cast

SCHEMA_VERSION = 1

TrialStatus = Literal[
    "passed",
    "project_crash",
    "collection_error",
    "test_assertion",
    "could_not_try",
    "flaky_baseline",
    "network_blocked",
    "timeout",
]

_VALID_TRIAL_STATUSES: frozenset[str] = frozenset(
    {
        "passed",
        "project_crash",
        "collection_error",
        "test_assertion",
        "could_not_try",
        "flaky_baseline",
        "network_blocked",
        "timeout",
    }
)


@dataclass(frozen=True)
class SourceLocation:
    """A project-relative source file path and 1-based line number."""

    file: str
    line: int

    def to_dict(self) -> dict[str, Any]:
        return {"file": self.file, "line": self.line}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> SourceLocation:
        return cls(file=str(data["file"]), line=int(data["line"]))


@dataclass(frozen=True)
class EnvReadEvent:
    """A runtime observation of an environment variable read during pytest."""

    name: str
    value: str | None
    is_set: bool
    file: str
    line: int
    test_nodeid: str | None
    import_time: bool
    source_api: str
    redacted: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "value": self.value,
            "is_set": self.is_set,
            "file": self.file,
            "line": self.line,
            "test_nodeid": self.test_nodeid,
            "import_time": self.import_time,
            "source_api": self.source_api,
            "redacted": self.redacted,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> EnvReadEvent:
        raw_val = data.get("value")
        raw_node = data.get("test_nodeid")
        return cls(
            name=str(data["name"]),
            value=None if raw_val is None else str(raw_val),
            is_set=bool(data["is_set"]),
            file=str(data["file"]),
            line=int(data["line"]),
            test_nodeid=None if raw_node is None else str(raw_node),
            import_time=bool(data["import_time"]),
            source_api=str(data["source_api"]),
            redacted=bool(data.get("redacted", False)),
        )


@dataclass(frozen=True)
class EnvWriteEvent:
    """A runtime observation of a test or code mutating an environment variable."""

    name: str
    action: str
    test_nodeid: str | None
    phase: str
    file: str
    line: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "action": self.action,
            "test_nodeid": self.test_nodeid,
            "phase": self.phase,
            "file": self.file,
            "line": self.line,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> EnvWriteEvent:
        raw_node = data.get("test_nodeid")
        return cls(
            name=str(data["name"]),
            action=str(data["action"]),
            test_nodeid=None if raw_node is None else str(raw_node),
            phase=str(data["phase"]),
            file=str(data["file"]),
            line=int(data["line"]),
        )


@dataclass(frozen=True)
class WatchResult:
    """Complete output from Step 1 (Watch)."""

    pytest_exit_code: int
    test_outcomes: dict[str, str]
    collected_tests: tuple[str, ...]
    reads: tuple[EnvReadEvent, ...]
    writes: tuple[EnvWriteEvent, ...]
    module_importers: dict[str, tuple[str, ...]]
    duration_seconds: float


@dataclass(frozen=True)
class CandidateEvidence:
    """Static source-code evidence for one candidate setting value."""

    value: str
    file: str
    line: int
    kind: str


@dataclass(frozen=True)
class StaticDomain:
    """Static analysis result for one environment variable across project source."""

    name: str
    values: tuple[str, ...]
    domain_known: bool
    evidence: tuple[CandidateEvidence, ...]
    read_locations: tuple[SourceLocation, ...]
    default_value: str | None = None
    case_normalizers: tuple[tuple[str, ...], ...] = ()


@dataclass(frozen=True)
class TrialResult:
    """Outcome of trying a single untried setting value against one test or collection."""

    setting: str
    value: str
    status: TrialStatus
    test_nodeid: str | None
    selection_reason: str
    file: str | None = None
    line: int | None = None
    exception_type: str | None = None
    message: str = ""
    duration_seconds: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "setting": self.setting,
            "value": self.value,
            "status": self.status,
            "test_nodeid": self.test_nodeid,
            "selection_reason": self.selection_reason,
            "file": self.file,
            "line": self.line,
            "exception_type": self.exception_type,
            "message": self.message,
            "duration_seconds": self.duration_seconds,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> TrialResult:
        raw_status = str(data["status"])
        if raw_status not in _VALID_TRIAL_STATUSES:
            raise ValueError(f"Unknown trial status: {raw_status}")
        raw_node = data.get("test_nodeid")
        raw_file = data.get("file")
        raw_line = data.get("line")
        raw_exc = data.get("exception_type")
        return cls(
            setting=str(data["setting"]),
            value=str(data["value"]),
            status=cast(TrialStatus, raw_status),
            test_nodeid=None if raw_node is None else str(raw_node),
            selection_reason=str(data["selection_reason"]),
            file=None if raw_file is None else str(raw_file),
            line=None if raw_line is None else int(raw_line),
            exception_type=None if raw_exc is None else str(raw_exc),
            message=str(data.get("message", "")),
            duration_seconds=float(data.get("duration_seconds", 0.0)),
        )


@dataclass(frozen=True)
class SettingReport:
    """Consolidated report for a single observed or statically discovered setting."""

    name: str
    sensitive: bool
    sensitivity_reason: str | None
    safe_to_try: bool
    import_time: bool
    read_locations: tuple[SourceLocation, ...]
    reader_tests: tuple[str, ...]
    selection_reason: str | None
    observed_values: tuple[str, ...]
    domain_known: bool
    candidate_values: tuple[str, ...]
    untried_values: tuple[str, ...]
    trials: tuple[TrialResult, ...]
    skipped_reason: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "sensitive": self.sensitive,
            "sensitivity_reason": self.sensitivity_reason,
            "safe_to_try": self.safe_to_try,
            "import_time": self.import_time,
            "read_locations": [loc.to_dict() for loc in self.read_locations],
            "reader_tests": list(self.reader_tests),
            "selection_reason": self.selection_reason,
            "observed_values": list(self.observed_values),
            "domain_known": self.domain_known,
            "candidate_values": list(self.candidate_values),
            "untried_values": list(self.untried_values),
            "trials": [trial.to_dict() for trial in self.trials],
            "skipped_reason": self.skipped_reason,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> SettingReport:
        raw_sens = data.get("sensitivity_reason")
        raw_sel = data.get("selection_reason")
        raw_skip = data.get("skipped_reason")
        return cls(
            name=str(data["name"]),
            sensitive=bool(data["sensitive"]),
            sensitivity_reason=None if raw_sens is None else str(raw_sens),
            safe_to_try=bool(data["safe_to_try"]),
            import_time=bool(data["import_time"]),
            read_locations=tuple(
                SourceLocation.from_dict(item) for item in data.get("read_locations", [])
            ),
            reader_tests=tuple(str(item) for item in data.get("reader_tests", [])),
            selection_reason=None if raw_sel is None else str(raw_sel),
            observed_values=tuple(str(item) for item in data.get("observed_values", [])),
            domain_known=bool(data["domain_known"]),
            candidate_values=tuple(str(item) for item in data.get("candidate_values", [])),
            untried_values=tuple(str(item) for item in data.get("untried_values", [])),
            trials=tuple(TrialResult.from_dict(item) for item in data.get("trials", [])),
            skipped_reason=None if raw_skip is None else str(raw_skip),
        )


@dataclass(frozen=True)
class RunSummary:
    """Aggregate counters for a complete ``untried run``."""

    settings_observed: int
    settings_with_untried: int
    settings_unknown_domain: int
    settings_sensitive: int
    planned_runs: int
    executed_runs: int
    project_crashes: int
    test_assertions: int
    could_not_try: int
    flaky_baseline: int
    network_blocked: int
    passed_trials: int
    timeouts: int

    @classmethod
    def from_settings(
        cls,
        settings: tuple[SettingReport, ...],
        *,
        planned_runs: int,
        executed_runs: int,
    ) -> RunSummary:
        all_trials = [trial for setting in settings for trial in setting.trials]
        return cls(
            settings_observed=len(settings),
            settings_with_untried=sum(1 for s in settings if s.untried_values),
            settings_unknown_domain=sum(
                1 for s in settings if not s.sensitive and not s.domain_known
            ),
            settings_sensitive=sum(1 for s in settings if s.sensitive),
            planned_runs=planned_runs,
            executed_runs=executed_runs,
            project_crashes=sum(
                1 for t in all_trials if t.status in {"project_crash", "collection_error"}
            ),
            test_assertions=sum(1 for t in all_trials if t.status == "test_assertion"),
            could_not_try=sum(1 for t in all_trials if t.status == "could_not_try"),
            flaky_baseline=sum(1 for t in all_trials if t.status == "flaky_baseline"),
            network_blocked=sum(1 for t in all_trials if t.status == "network_blocked"),
            passed_trials=sum(1 for t in all_trials if t.status == "passed"),
            timeouts=sum(1 for t in all_trials if t.status == "timeout"),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "settings_observed": self.settings_observed,
            "settings_with_untried": self.settings_with_untried,
            "settings_unknown_domain": self.settings_unknown_domain,
            "settings_sensitive": self.settings_sensitive,
            "planned_runs": self.planned_runs,
            "executed_runs": self.executed_runs,
            "project_crashes": self.project_crashes,
            "test_assertions": self.test_assertions,
            "could_not_try": self.could_not_try,
            "flaky_baseline": self.flaky_baseline,
            "network_blocked": self.network_blocked,
            "passed_trials": self.passed_trials,
            "timeouts": self.timeouts,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> RunSummary:
        return cls(
            settings_observed=int(data["settings_observed"]),
            settings_with_untried=int(data["settings_with_untried"]),
            settings_unknown_domain=int(data["settings_unknown_domain"]),
            settings_sensitive=int(data["settings_sensitive"]),
            planned_runs=int(data["planned_runs"]),
            executed_runs=int(data["executed_runs"]),
            project_crashes=int(data["project_crashes"]),
            test_assertions=int(data["test_assertions"]),
            could_not_try=int(data["could_not_try"]),
            flaky_baseline=int(data["flaky_baseline"]),
            network_blocked=int(data["network_blocked"]),
            passed_trials=int(data["passed_trials"]),
            timeouts=int(data["timeouts"]),
        )


@dataclass(frozen=True)
class RunReport:
    """Top-level persisted report written to ``.untried/last_run.json``."""

    schema_version: int
    tool_version: str
    project_root: str
    timestamp_utc: str
    watch_exit_code: int
    watch_test_count: int
    watch_failed_count: int
    safe_to_try: tuple[str, ...]
    block_network: bool
    max_runs: int | None
    planned_trial_runs: int
    planned_baseline_runs: int
    settings: tuple[SettingReport, ...]
    summary: RunSummary

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "tool_version": self.tool_version,
            "project_root": self.project_root,
            "timestamp_utc": self.timestamp_utc,
            "watch_exit_code": self.watch_exit_code,
            "watch_test_count": self.watch_test_count,
            "watch_failed_count": self.watch_failed_count,
            "safe_to_try": list(self.safe_to_try),
            "block_network": self.block_network,
            "max_runs": self.max_runs,
            "planned_trial_runs": self.planned_trial_runs,
            "planned_baseline_runs": self.planned_baseline_runs,
            "settings": [setting.to_dict() for setting in self.settings],
            "summary": self.summary.to_dict(),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> RunReport:
        raw_max = data.get("max_runs")
        return cls(
            schema_version=int(data["schema_version"]),
            tool_version=str(data["tool_version"]),
            project_root=str(data["project_root"]),
            timestamp_utc=str(data["timestamp_utc"]),
            watch_exit_code=int(data["watch_exit_code"]),
            watch_test_count=int(data["watch_test_count"]),
            watch_failed_count=int(data["watch_failed_count"]),
            safe_to_try=tuple(str(item) for item in data.get("safe_to_try", [])),
            block_network=bool(data["block_network"]),
            max_runs=None if raw_max is None else int(raw_max),
            planned_trial_runs=int(data["planned_trial_runs"]),
            planned_baseline_runs=int(data["planned_baseline_runs"]),
            settings=tuple(SettingReport.from_dict(item) for item in data.get("settings", [])),
            summary=RunSummary.from_dict(data["summary"]),
        )

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), indent=2, sort_keys=False) + "\n"

    @classmethod
    def from_json(cls, text: str) -> RunReport:
        parsed = json.loads(text)
        if not isinstance(parsed, dict):
            raise ValueError("Report JSON root must be an object")
        return cls.from_dict(parsed)
