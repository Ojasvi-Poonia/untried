# Real-World Evaluation Findings (v0.1.0)

To test `untried` on real codebases beyond synthetic examples, we ran it on five mature, open-source Python projects pinned to exact commit SHAs.

## Reproducing These Results

All numbers in this document come directly from running:

```bash
uv run python scripts/eval_oss.py
```

The script clones each repository at its pinned commit into `.oss-eval/`, creates an isolated Python 3.12 virtual environment with that project's test dependencies, runs `untried run` with `--fail-on none`, and emits the raw JSON summary.

## Summary Table

| Project | Pinned Commit | Watch Tests (Failed) | Observed Settings | Settings with Untried Values | Trial Runs Executed | Project Crashes | Test Assertions Failed | Could Not Try | Flaky Baseline | Passed Trials |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| [`pallets/flask`](https://github.com/pallets/flask) | `49943b5a94` | 494 (0) | 19 | 3 | 6 / 6 | 0 | 0 | 912 | 0 | 168 |
| [`Textualize/rich`](https://github.com/Textualize/rich) | `7d1483398f` | 981 (0) | 10 | 4 | 7 / 7 | 0 | 68 | 276 | 0 | 1,634 |
| [`pallets/click`](https://github.com/pallets/click) | `600d7720ea` | 33,707 (0) | 166 | 1 | 1 / 1 | 0 | 0 | 2 | 0 | 86 |
| [`hynek/structlog`](https://github.com/hynek/structlog) | `3403c4e526` | 921 (0) | 2 | 0 | 0 / 0 | 0 | 0 | 0 | 0 | 0 |
| [`fastapi/typer`](https://github.com/fastapi/typer) | `317e29c5fa` | 101 (0) | 12 | 0 | 0 / 0 | 0 | 0 | 0 | 0 | 0 |

Across all five projects (36,204 watched tests total), Watch changed **zero** baseline test outcomes.

## Per-Project Breakdown

### 1. `pallets/flask` (`49943b5a94413a530761350f04e896f76e8d620e`)

- **Safe settings tried:** `FLASK_DEBUG`, `FLASK_RUN_FROM_CLI`, `FLASK_SKIP_DOTENV`.
- **What `untried` found:**
  - `FLASK_SKIP_DOTENV`: Observed only `"1"` during Watch; static analysis discovered `{"0", "false", "no"}` from `get_load_dotenv`. Trying `"0"`, `"false"`, and `"no"` passed 56 of 57 reader tests per value (168 passed total) and accurately marked `tests/test_cli.py::test_disable_dotenv_from_env` as `could_not_try` because that test sets `FLASK_SKIP_DOTENV` itself at `tests/test_cli.py:580`.
  - `FLASK_DEBUG` (`"false"`, `"no"`) and `FLASK_RUN_FROM_CLI` (`"true"`): All 437 and 35 reader tests were reported as `could_not_try` because Flask's autouse fixture in `tests/conftest.py:22` clears `FLASK_*` environment variables before every test.
- **False alarm / nuance:** Flask's tests exercised `"False"` and `"No"` (capitalized) for `FLASK_DEBUG`, while `get_debug_flag()` compares `val.lower() not in {"0", "false", "no"}`. Because v0.1 compares observed and candidate values case-sensitively, `"false"` and `"no"` were flagged as untried even though `"False"` and `"No"` already ran.
- **Update after the case fix (#7):** Re-running the Flask part of the evaluation (`uv run python scripts/eval_oss.py --project flask`) at untried commit `1fdf6a2` ("fix: compare case-normalized environment values (#7)"), against the same pinned Flask commit, no longer reports `"false"` or `"no"` as untried for `FLASK_DEBUG`: its observed values are `""`, `"0"`, `"False"`, `"No"` and `"True"`, its candidates are `{"0", "false", "no"}`, and its untried list is now empty. Flask's settings with untried values drop from 3 to 2 (`FLASK_RUN_FROM_CLI` and `FLASK_SKIP_DOTENV` remain), trial runs from 6 to 4, and `could_not_try` reports from 912 to 38 (the 437 `FLASK_DEBUG` reader tests are no longer retried for the two spellings that already ran). Watch still passes 494/494, passed trials stay at 168, and project crashes stay at 0. The v0.1.0 numbers in the summary table above are unchanged.
- **Bugs found in `untried` itself:** Running Watch on Flask initially caused 4 failures in `tests/test_cli.py` because our first prototype wrapped `builtins.__import__`, adding an extra frame to `ImportError.__traceback__` and breaking Flask's `locate_app` check (`tb.tb_next is None`). Replacing the import wrapper with eager `importlib.util.find_spec("pydantic_settings")` patching restored 494/494 passing tests.

### 2. `Textualize/rich` (`7d1483398facc2a90e7dd247cf5a355980fb2d97`)

- **Safe settings tried:** `TTY_INTERACTIVE`, `TTY_COMPATIBLE`, `TERM`, `FORCE_COLOR`.
- **What `untried` found:**
  - `TERM`: Observed `"dumb"`; untried `""` and `"unknown"` both passed across all 267 reader tests (534 passed).
  - `TTY_COMPATIBLE`: Observed `""`; static analysis found `{"", "0", "1"}`.
    - `"0"`: 275 passed, 1 `test_assertion` (`tests/test_console.py::test_tty_compatible` asserting default behavior).
    - `"1"`: 210 passed, 66 `test_assertion` failures (snapshot tests expecting non-TTY plain output failed equality checks when ANSI escape sequences turned on). **Zero** crashes in `rich`'s own code.
  - `TTY_INTERACTIVE`: Observed unset; static analysis found `{"0", "1"}`.
    - `"0"`: 308/308 passed.
    - `"1"`: 307 passed, 1 `test_assertion` (`tests/test_console.py::test_tty_interactive`).
  - `FORCE_COLOR`: All 276 reader tests reported `could_not_try` because `tests/conftest.py:7` clears `FORCE_COLOR`.
- **Improvements driven in `untried`:**
  - `rich.console.Console` aliases `os.environ` onto a class attribute (`_environ = os.environ`) and local variable (`environ = self._environ`). Adding `os.environ` alias tracking to `compare.py` surfaced all four finite domains above.
  - Because `rich` has a `tests/` directory without a root `[tool.pytest.ini_options]`, running pytest with explicit `tests/...` node IDs caused pytest to shrink `rootdir` to `tests/`, dropping the `tests/` prefix from `item.nodeid` and initially misclassifying all 319 baseline tests as `flaky_baseline`. Normalizing plugin node IDs relative to `project_root` eliminated all 1,978 false `flaky_baseline` reports.

### 3. `pallets/click` (`600d7720ea0f32a8e51ae09a75836234e101158c`)

- **Safe settings tried:** `TERM`.
- **What `untried` found:**
  - `TERM`: Observed `"dumb"`; untried `"emacs"` passed 86 of 88 reader tests and reported 2 tests as `could_not_try` (`tests/test_termui.py:991` clears `TERM` itself).
- **False alarm / noise observed:** Click's `CliRunner` in `src/click/testing.py` snapshots and restores every variable in `os.environ` during CLI isolation tests. Because `testing.py` lives under `src/click/`, Watch recorded 166 host environment variables (157 marked `unknown`, 8 automatically flagged as `sensitive` and redacted — including host tokens, SSH socket paths, and session keys). No secret values were written to disk or tried.

### 4. `hynek/structlog` (`3403c4e52671e1945ba2cd354f5b69589c17ef38`)

- **Result:** Nothing to try (0 untried values, 0 trials).
- **Why:** `src/structlog/_config.py:37-38` reads `NO_COLOR` and `FORCE_COLOR` at import time using `os.environ.get("NO_COLOR", "") != ""`. Static analysis sees only the literal `""` (already observed during Watch) and refuses to guess arbitrary non-empty strings.

### 5. `fastapi/typer` (`317e29c5faaa9e6d0607706f5a5c663f9262e473`)

- **Scope run:** `tests/test_rich_utils.py`, `tests/test_completion`, `tests/test_tracebacks.py` (101 tests, 0 failures).
- **Result:** Nothing to try (12 observed settings, all 12 reported as `unknown`).
- **Why:** `typer/rich_utils.py` reads 6 settings at import time (`FORCE_COLOR`, `GITHUB_ACTIONS`, `PY_COLORS`, `TERMINAL_WIDTH`, `TYPER_USE_RICH`, `_TYPER_FORCE_DISABLE_TERMINAL`), using bare truthiness (`if getenv(...)`) or integer conversion (`int(getenv("TERMINAL_WIDTH"))`). With no comparisons, `match`, dicts, enums, `Literal`, or `BaseSettings` domains, `untried` honestly reports `unknown` instead of guessing.

## Honest Assessment

- **Did v0.1 find crashes in these five open-source libraries?** **No — 0 crashes in project code.**
- **Why:** Mature, widely published Python *libraries* have small environment-variable surfaces dominated by presence/non-empty flags (`NO_COLOR`, `FORCE_COLOR`, `GITHUB_ACTIONS`), and their test suites frequently isolate environment variables via autouse `conftest.py` fixtures (which `untried` correctly detects as `could_not_try`).
- **What did work as designed:**
  - Zero altered test results during Watch across 36,204 tests.
  - Clean separation of 68 `rich` snapshot `test_assertion` failures from `project_crash` (zero false crash reports).
  - Reliable `could_not_try` detection across autouse `conftest.py` fixtures and test-local `monkeypatch` overrides.
  - Reliable automatic redaction of host credentials/tokens/sockets encountered via `click.testing.CliRunner`.
- **Recommendation before adding features:** Evaluate `untried` on real **application services** (web APIs and workers that use `pydantic-settings`, mode switches, and backend lookup dicts — the primary target user described in `docs/design.md`) before expanding scope in v0.2 (such as case-folded domain deduplication, opt-in non-empty probe values for `!= ""` checks, or ignoring test-helper modules like `testing.py`).
