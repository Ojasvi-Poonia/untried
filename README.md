# untried

[![CI](https://github.com/Ojasvi-Poonia/untried/actions/workflows/ci.yml/badge.svg)](https://github.com/Ojasvi-Poonia/untried/actions/workflows/ci.yml)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](https://www.python.org/downloads/)
[![License: Apache-2.0](https://img.shields.io/badge/license-Apache--2.0-green.svg)](LICENSE)

`untried` finds the environment-variable configuration values your `pytest` suite has never tried, then safely tries them.

## The problem

Line coverage tells you which lines ran, not which settings they ran under. Take this function:

```python
FEES = {"sandbox": 0}

def calculate_fee() -> tuple[int, str]:
    mode = os.getenv("PAYMENT_MODE", "sandbox")
    fee = FEES[mode]
    label = "LIVE" if mode == "live" else "TEST"
    return fee, label
```

If every test runs with the default `"sandbox"`, all three lines execute. The last line shows that `"live"` is a handled value, but `FEES` has no entry for it. Nothing fails until production switches `PAYMENT_MODE=live`.

## How `untried` works

`untried run` executes three deterministic steps with no AI calls and only `pytest` as a runtime dependency:

1. Watch: runs your existing `pytest` suite once and records every environment variable read from project code (`os.environ`, `os.getenv`, and `pydantic-settings`), along with the file, line, observed value, and owning test or import-time module.
2. Compare: parses your Python source with `ast` to collect finite candidate values from comparisons (`==`, `!=`, `in`, `not in`), `match` statements, dictionary lookups, `Enum` and `StrEnum` types, `Literal` annotations, and `pydantic-settings` `BaseSettings` classes. If finite values cannot be worked out statically, `untried` reports `unknown` instead of guessing.
3. Try: for settings you explicitly list in `safe_to_try`, checks the selected tests against the original environment first to catch flakiness, then re-runs only those tests in a fresh `pytest` process per untried value with Python IPv4/IPv6 sockets blocked by default.

## Quick example

This repository includes [`examples/sample_app`](examples/sample_app/), whose regular `pytest` suite passes all 6 tests (`uv run pytest examples/sample_app`). Running:

```bash
uv run untried run examples/sample_app
```

prints:

```text
Planning 5 trial run(s) (plus 1 baseline run) across 5 safe setting(s)...
untried v0.1.0 — 7 setting(s) observed, 5 with untried value(s)
Watch: 6 test(s) collected, 0 failed (pytest exit code 0)

APP_BANNER  [not in safe_to_try]
  Read at:     src/sample_app/settings.py:10 (tests/test_settings.py::test_format_log_contains_message)
  Tried:       welcome
  Untried:     unknown
  Note:        unknown domain

APP_LANG  [safe to try]
  Read at:     src/sample_app/billing.py:18 (tests/test_billing.py::test_default_greeting)
  Tried:       en
  Untried:     fr
  Trial results:
    fr -> TEST ASSERTION FAILED (AssertionError: assert 'bonjour' == 'hello')
      at tests/test_billing.py:11 in tests/test_billing.py::test_default_greeting

APP_LOG_FORMAT  [safe to try]
  Read at:     src/sample_app/settings.py:10 (tests/test_settings.py::test_format_log_contains_message)
  Tried:       plain
  Untried:     json
  Trial results:
    json -> PASSED
      in tests/test_settings.py::test_format_log_contains_message

CACHE_BACKEND  [safe to try]
  Read at:     src/sample_app/cache.py:9 (tests/test_cache.py::test_cache_sets_own_env)
  Tried:       memory
  Untried:     redis
  Trial results:
    redis -> COULD NOT TRY (test set CACHE_BACKEND itself at tests/test_cache.py:8)
      at tests/test_cache.py:8 in tests/test_cache.py::test_cache_sets_own_env

PAYMENT_MODE  [safe to try]
  Read at:     src/sample_app/billing.py:11 (tests/test_billing.py::test_calculate_fee_default)
  Tried:       sandbox
  Untried:     live
  Trial results:
    live -> CRASH IN PROJECT CODE (KeyError: 'live')
      at src/sample_app/billing.py:12 in tests/test_billing.py::test_calculate_fee_default

STORAGE_BACKEND  [safe to try, import-time]
  Read at:     src/sample_app/storage.py:7 (import-time read in src/sample_app/storage.py; selected 1 test(s) importing it)
  Tried:       memory
  Untried:     s3
  Trial results:
    s3 -> CRASH IN PROJECT CODE (RuntimeError: s3 bucket configuration missing)
      at src/sample_app/storage.py:15 in tests/test_storage.py::test_storage_backend

STRIPE_API_KEY  [blocked: sensitive]
  Read at:     src/sample_app/billing.py:25 (tests/test_billing.py::test_stripe_key_present)
  Tried:       <redacted>
  Untried:     not analyzed (name looks like a secret or credential)

Summary: 5/5 trial run(s) executed | crashes in project code: 2 | test assertions failed: 1 | could not try: 1 | flaky baseline: 0 | network blocked: 0 | passed: 1
```

View the saved report again without re-running tests:

```bash
uv run untried report examples/sample_app
uv run untried report examples/sample_app --format json
```

## Installation

`untried` requires Python 3.11 or later. Its only runtime dependency is `pytest>=8.0`; TOML parsing, AST analysis, JSON output, CLI parsing, and socket blocking all use the standard library.

From source with `uv`:

```bash
git clone https://github.com/Ojasvi-Poonia/untried.git
cd untried
uv sync
uv run untried --version
```

Or install into an existing project environment with `pip`:

```bash
pip install git+https://github.com/Ojasvi-Poonia/untried.git
```

## Configuration

Nothing is tried unless you list the setting in `safe_to_try`. Running `untried run` with an empty `safe_to_try` executes Watch and Compare only and leaves all test results unchanged.

Configure `[tool.untried]` in `pyproject.toml` (or use top-level keys in `.untried.toml`):

```toml
[tool.untried]
source_paths = ["src"]
exclude_paths = ["src/helpers", "src/*/testing.py"]
safe_to_try = ["PAYMENT_MODE", "STORAGE_BACKEND"]
max_runs = 20
timeout_seconds = 60
block_network = true
fail_on = "crash" # crash | any-failure | untried | none
```

Watch and Compare skip reads from the listed project-relative directories and file
patterns. Use forward slashes. A wildcard can span directories. Repeat `--exclude`
to add paths for one run, for example `untried run --exclude src/click/testing.py`.
The excluded modules still run when imported by your tests.

### CLI reference

```bash
# Discover settings and preview planned trial runs without executing them
untried run --dry-run

# Allow specific variables on the command line and cap total runs
untried run --allow PAYMENT_MODE --max-runs 5

# Run against another project's virtual environment
untried run /path/to/project --python /path/to/project/.venv/bin/python

# Forward arguments to pytest during Watch
untried run -- -k billing

# Machine-readable JSON output for CI
untried run --format json --fail-on crash

# Re-display the last saved run (.untried/last_run.json)
untried report --format text
```

### Trial outcome labels

A failure under an untried setting is not always a defect in application code; a test may rightly assert default behavior. `untried` classifies each outcome neutrally and never labels a result a bug:

| Outcome | Meaning |
| --- | --- |
| `CRASH IN PROJECT CODE` | Unhandled exception originating inside project source code. |
| `CRASH AT IMPORT/COLLECTION` | Unhandled exception raised while importing project modules with the new value. |
| `TEST ASSERTION FAILED` | `AssertionError` or `pytest.fail` raised inside a test file. |
| `COULD NOT TRY` | The test (or a fixture) set or cleared the variable itself, hiding the injected value. |
| `FLAKY BASELINE (not blamed)` | Re-running with the original environment failed, so the new value is not blamed. |
| `NETWORK BLOCKED` | Code tried to open an IPv4/IPv6 socket and hit the default network guard. |
| `TIMED OUT` | The trial subprocess exceeded `timeout_seconds`. |
| `PASSED` | The selected test ran with the injected value and passed. |

### Exit codes

| Code | Meaning |
| --- | --- |
| `0` | Completed with no outcomes matching `--fail-on`. |
| `1` | Findings matched `--fail-on` (`crash` by default, or `any-failure` / `untried`). |
| `2` | Invalid configuration, missing saved report, or CLI usage error. |

## Safety model and limits

Trying alternative settings runs real code, so `untried` enforces strict defaults and documents where those defaults stop:

- Opt-in allowlist: only settings explicitly named in `safe_to_try` or `--allow` are tried.
- Sensitive denylist: variables whose names or values look like secrets, tokens, credentials, URLs, IP addresses, or hostnames are blocked even if listed in `safe_to_try`. Their values are redacted in memory before writing temporary trace files or `.untried/last_run.json`.
- Import-time reads: each untried value runs in a fresh `pytest` process so module-level `os.getenv(...)` reads pick up the new value. When a setting is read at import time, `untried` selects tests that transitively import that module (or all collected tests if the module is imported globally) and states the selection method in the report.
- What network blocking does not stop: during trials, `untried` patches Python's `socket` module (`connect`, `connect_ex`, `sendto`, `create_connection`) to block `AF_INET` and `AF_INET6` while keeping `AF_UNIX` working for Python and `pytest` internals. This does **not** stop external subprocesses (`curl`, `git`, database CLIs), native C or Rust extensions calling OS `connect(2)` directly, local filesystem writes or SQLite edits, or local Unix sockets and IPC side effects.
- v0.1 scope: environment variables only (`os.environ`, `os.getenv`, `pydantic-settings`). Feature flag services, config files (`.env`, YAML, JSON, TOML), multi-setting combinations, other languages, dashboards, and AI models are out of scope.

## Real-world evaluation

We ran `untried` on five pinned open-source Python libraries (`flask`, `rich`, `click`, `structlog`, and `typer`, covering 36,204 tests total) using a repeatable script:

```bash
uv run python scripts/eval_oss.py
```

Across those five mature libraries, Watch changed zero test results, `untried` separated 68 `rich` snapshot assertion failures from crashes, detected autouse `conftest.py` overrides as `could_not_try`, and found **0 crashes in project code**. Full results, false alarms, and projects where nothing turned up are documented in [docs/findings.md](docs/findings.md). Architecture details are in [docs/design.md](docs/design.md).

## Contributing

Contributions are welcome, especially bug reports from real application services, static-analysis improvements, and CLI polish. See [CONTRIBUTING.md](CONTRIBUTING.md) for local setup and check the [open issues](https://github.com/Ojasvi-Poonia/untried/issues) for starter tasks.

```bash
uv sync
uv run ruff check src tests examples scripts
uv run ruff format --check src tests examples scripts
uv run mypy --strict src tests
uv run pytest
```

## License

Apache-2.0. See [LICENSE](LICENSE).
