from __future__ import annotations

from pathlib import Path

from untried.config import load_config
from untried.runner import TrialPlan, run_pipeline


def _write_project(root: Path, files: dict[str, str]) -> None:
    for rel_path, content in files.items():
        path = root / rel_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")


def test_runner_separates_project_crash_from_test_assertion(tmp_path: Path) -> None:
    _write_project(
        tmp_path,
        {
            "app/billing.py": (
                "import os\n"
                "\n"
                "FEES = {'sandbox': 0}\n"
                "\n"
                "def calculate_fee() -> tuple[int, str]:\n"
                "    mode = os.getenv('PAYMENT_MODE', 'sandbox')\n"
                "    fee = FEES[mode]\n"
                "    label = 'LIVE' if mode == 'live' else 'TEST'\n"
                "    return fee, label\n"
                "\n"
                "def greeting() -> str:\n"
                "    lang = os.getenv('APP_LANG', 'en')\n"
                "    if lang == 'fr':\n"
                "        return 'bonjour'\n"
                "    return 'hello'\n"
            ),
            "tests/test_billing.py": (
                "from app.billing import calculate_fee, greeting\n"
                "\n"
                "def test_fee():\n"
                "    assert calculate_fee() == (0, 'TEST')\n"
                "\n"
                "def test_default_greeting():\n"
                "    assert greeting() == 'hello'\n"
            ),
        },
    )

    seen_plans: list[TrialPlan] = []
    cfg = load_config(tmp_path, allow_extra=["PAYMENT_MODE", "APP_LANG"])
    report = run_pipeline(cfg, on_plan=seen_plans.append)

    assert len(seen_plans) == 1
    assert seen_plans[0].trial_run_count == 2
    assert seen_plans[0].baseline_run_count == 1

    by_name = {s.name: s for s in report.settings}

    pm = by_name["PAYMENT_MODE"]
    assert len(pm.trials) == 1
    assert pm.trials[0].value == "live"
    assert pm.trials[0].status == "project_crash"
    assert pm.trials[0].exception_type == "KeyError"
    assert pm.trials[0].file == "app/billing.py"
    assert pm.trials[0].line == 7
    assert pm.trials[0].test_nodeid == "tests/test_billing.py::test_fee"

    lang = by_name["APP_LANG"]
    assert len(lang.trials) == 1
    assert lang.trials[0].value == "fr"
    assert lang.trials[0].status == "test_assertion"
    assert lang.trials[0].exception_type == "AssertionError"
    assert lang.trials[0].file == "tests/test_billing.py"


def test_runner_handles_import_time_read_in_fresh_process(tmp_path: Path) -> None:
    _write_project(
        tmp_path,
        {
            "app/storage.py": (
                "import os\n"
                "\n"
                "BACKENDS = {'memory': 'mem://'}\n"
                "STORAGE_BACKEND = os.getenv('STORAGE_BACKEND', 'memory')\n"
                "ENDPOINT = BACKENDS[STORAGE_BACKEND]\n"
                "\n"
                "def get_endpoint() -> str:\n"
                "    if STORAGE_BACKEND == 's3':\n"
                "        return 's3://bucket'\n"
                "    return ENDPOINT\n"
            ),
            "tests/test_storage.py": (
                "from app.storage import get_endpoint\n"
                "\n"
                "def test_endpoint():\n"
                "    assert get_endpoint() == 'mem://'\n"
            ),
        },
    )

    cfg = load_config(tmp_path, allow_extra=["STORAGE_BACKEND"])
    report = run_pipeline(cfg)
    by_name = {s.name: s for s in report.settings}
    st = by_name["STORAGE_BACKEND"]
    assert st.import_time is True
    assert st.selection_reason is not None
    assert "import-time" in st.selection_reason
    assert len(st.trials) == 1
    assert st.trials[0].value == "s3"
    assert st.trials[0].status == "collection_error"
    assert st.trials[0].exception_type == "KeyError"


def test_runner_detects_test_setting_its_own_variable(tmp_path: Path) -> None:
    _write_project(
        tmp_path,
        {
            "app/cache.py": (
                "import os\n"
                "\n"
                "def cache_driver() -> str:\n"
                "    driver = os.getenv('CACHE_BACKEND', 'memory')\n"
                "    if driver == 'redis':\n"
                "        raise RuntimeError('redis not configured')\n"
                "    return driver\n"
            ),
            "tests/test_cache.py": (
                "from app.cache import cache_driver\n"
                "\n"
                "def test_cache_hardcoded(monkeypatch):\n"
                "    monkeypatch.setenv('CACHE_BACKEND', 'memory')\n"
                "    assert cache_driver() == 'memory'\n"
            ),
        },
    )

    cfg = load_config(tmp_path, allow_extra=["CACHE_BACKEND"])
    report = run_pipeline(cfg)
    cache = {s.name: s for s in report.settings}["CACHE_BACKEND"]
    assert len(cache.trials) == 1
    assert cache.trials[0].value == "redis"
    assert cache.trials[0].status == "could_not_try"
    assert "CACHE_BACKEND" in cache.trials[0].message


def test_runner_does_not_blame_new_value_for_flaky_baseline_test(tmp_path: Path) -> None:
    marker = tmp_path / "run_count.txt"
    _write_project(
        tmp_path,
        {
            "app/flaky.py": (
                "import os\n"
                "from pathlib import Path\n"
                "\n"
                "def work() -> str:\n"
                "    mode = os.getenv('WORK_MODE', 'a')\n"
                "    marker = Path(__file__).resolve().parent.parent / 'run_count.txt'\n"
                "    count = int(marker.read_text()) if marker.exists() else 0\n"
                "    marker.write_text(str(count + 1))\n"
                "    # Passes on watch (count==0), fails on baseline re-run (count==1).\n"
                "    if count == 1:\n"
                "        raise RuntimeError('flaky failure')\n"
                "    return 'ok' if mode == 'b' else 'ok'\n"
            ),
            "tests/test_flaky.py": (
                "from app.flaky import work\ndef test_flaky():\n    assert work() == 'ok'\n"
            ),
        },
    )
    assert not marker.exists()

    cfg = load_config(tmp_path, allow_extra=["WORK_MODE"])
    report = run_pipeline(cfg)
    wm = {s.name: s for s in report.settings}["WORK_MODE"]
    assert len(wm.trials) == 1
    assert wm.trials[0].status == "flaky_baseline"
    assert report.summary.project_crashes == 0
    assert report.summary.flaky_baseline == 1


def test_runner_blocks_network_by_default_and_refuses_sensitive_settings(tmp_path: Path) -> None:
    _write_project(
        tmp_path,
        {
            "app/net.py": (
                "import os\n"
                "import socket\n"
                "\n"
                "def sync_data() -> str:\n"
                "    _secret = os.getenv('STRIPE_API_KEY', 'sk_live_secret12345')\n"
                "    mode = os.getenv('SYNC_MODE', 'offline')\n"
                "    if mode == 'online':\n"
                "        socket.create_connection(('example.com', 443), timeout=1)\n"
                "    return 'done'\n"
            ),
            "tests/test_net.py": (
                "from app.net import sync_data\n"
                "def test_sync():\n"
                "    assert sync_data() == 'done'\n"
            ),
        },
    )

    cfg = load_config(tmp_path, allow_extra=["SYNC_MODE", "STRIPE_API_KEY"])
    report = run_pipeline(cfg)
    by_name = {s.name: s for s in report.settings}

    # Sensitive setting is NEVER tried even though listed in allow_extra.
    secret = by_name["STRIPE_API_KEY"]
    assert secret.sensitive is True
    assert secret.safe_to_try is False
    assert secret.trials == ()
    assert "sk_live_secret12345" not in report.to_json()

    # Outbound socket connection is blocked by default.
    sync = by_name["SYNC_MODE"]
    assert len(sync.trials) == 1
    assert sync.trials[0].value == "online"
    assert sync.trials[0].status == "network_blocked"


def test_runner_respects_empty_safe_to_try_and_max_runs(tmp_path: Path) -> None:
    _write_project(
        tmp_path,
        {
            "app/modes.py": (
                "import os\n"
                "def get_mode() -> str:\n"
                "    m = os.getenv('MODE', 'a')\n"
                "    if m in ('a', 'b', 'c', 'd'):\n"
                "        return m\n"
                "    return 'a'\n"
            ),
            "tests/test_modes.py": (
                "from app.modes import get_mode\ndef test_mode():\n    assert get_mode() == 'a'\n"
            ),
        },
    )

    # Empty safe_to_try runs 0 trials and preserves test pass count.
    cfg_empty = load_config(tmp_path)
    report_empty = run_pipeline(cfg_empty)
    assert report_empty.planned_trial_runs == 0
    assert report_empty.summary.executed_runs == 0
    assert report_empty.watch_exit_code == 0
    assert report_empty.watch_test_count == 1
    assert report_empty.watch_failed_count == 0

    # max_runs=1 executes only 1 trial out of 3 untried values.
    cfg_limited = load_config(tmp_path, allow_extra=["MODE"], max_runs=1)
    report_limited = run_pipeline(cfg_limited)
    assert report_limited.planned_trial_runs == 1
    assert report_limited.summary.executed_runs == 1
    mode_setting = {s.name: s for s in report_limited.settings}["MODE"]
    assert len(mode_setting.trials) == 1

    assert run_pipeline(cfg_empty, only=("MODE",)).planned_trial_runs == 0
    excluded = run_pipeline(cfg_limited, only=("OTHER",))
    assert excluded.planned_trial_runs == 0
    assert excluded.summary.executed_runs == 0


def test_runner_normalizes_nodeids_when_pytest_shrinks_rootdir_to_tests(tmp_path: Path) -> None:
    """Regression test: repos with tests/pytest.ini or tests/conftest.py shift rootdir."""
    _write_project(
        tmp_path,
        {
            "pkg/cfg.py": (
                "import os\n"
                "def get_mode() -> str:\n"
                "    m = os.getenv('APP_MODE', 'dev')\n"
                "    if m == 'prod':\n"
                "        raise RuntimeError('prod crash')\n"
                "    return m\n"
            ),
            "tests/pytest.ini": "[pytest]\n",
            "tests/test_cfg.py": (
                "from pkg.cfg import get_mode\ndef test_dev():\n    assert get_mode() == 'dev'\n"
            ),
        },
    )

    cfg = load_config(tmp_path, allow_extra=["APP_MODE"])
    report = run_pipeline(cfg)
    setting = {s.name: s for s in report.settings}["APP_MODE"]
    assert len(setting.trials) == 1
    assert setting.trials[0].status == "project_crash"
    assert report.summary.flaky_baseline == 0
