from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from untried.compare import analyze_project
from untried.watch import run_watch


def _write_project(root: Path, files: dict[str, str]) -> None:
    for rel_path, content in files.items():
        path = root / rel_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")


def test_watch_and_static_scan_skip_the_same_helpers(tmp_path: Path) -> None:
    _write_project(
        tmp_path,
        {
            "app/testing.py": "import os\nMODE = os.getenv('HELPER_MODE', 'local')\n",
            "helpers/temp.py": "import os\nMODE = os.getenv('TEMP_MODE', 'local')\n",
            "helpers_extra/live.py": "import os\nMODE = os.getenv('APP_MODE', 'local')\n",
            "test_app.py": (
                "import app.testing, helpers.temp, helpers_extra.live\n"
                "def test_load():\n    assert helpers_extra.live.MODE is not None\n"
            ),
        },
    )
    paths = ("helpers", "*/testing.py")
    watched = run_watch(tmp_path, exclude_paths=paths)
    assert watched.pytest_exit_code == 0
    assert {read.name for read in watched.reads} == {"APP_MODE"}
    assert set(analyze_project(tmp_path)) == {"APP_MODE", "HELPER_MODE", "TEMP_MODE"}
    assert set(analyze_project(tmp_path, exclude_paths=paths)) == {"APP_MODE"}


def test_watch_records_os_getenv_and_environ_per_test(tmp_path: Path) -> None:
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
                "def get_region() -> str:\n"
                "    return os.environ.get('APP_REGION', 'us')\n"
            ),
            "tests/test_billing.py": (
                "from app.billing import calculate_fee, get_region\n"
                "\n"
                "def test_fee():\n"
                "    assert calculate_fee() == (0, 'TEST')\n"
                "\n"
                "def test_region():\n"
                "    assert get_region() == 'us'\n"
            ),
        },
    )

    result = run_watch(tmp_path)
    assert result.pytest_exit_code == 0
    assert result.test_outcomes == {
        "tests/test_billing.py::test_fee": "passed",
        "tests/test_billing.py::test_region": "passed",
    }

    by_name = {r.name: r for r in result.reads}
    assert "PAYMENT_MODE" in by_name
    pm = by_name["PAYMENT_MODE"]
    assert pm.value == "sandbox"
    assert pm.is_set is False
    assert pm.file == "app/billing.py"
    assert pm.line == 6
    assert pm.test_nodeid == "tests/test_billing.py::test_fee"
    assert pm.import_time is False
    assert pm.source_api == "os.getenv"

    assert "APP_REGION" in by_name
    reg = by_name["APP_REGION"]
    assert reg.value == "us"
    assert reg.file == "app/billing.py"
    assert reg.line == 12
    assert reg.test_nodeid == "tests/test_billing.py::test_region"
    assert reg.import_time is False


def test_watch_records_import_time_reads_and_module_importers(tmp_path: Path) -> None:
    _write_project(
        tmp_path,
        {
            "app/storage.py": (
                "import os\n"
                "\n"
                "STORAGE_BACKEND = os.getenv('STORAGE_BACKEND', 'memory')\n"
                "\n"
                "def backend_name() -> str:\n"
                "    return STORAGE_BACKEND\n"
            ),
            "app/other.py": "def ping() -> str:\n    return 'pong'\n",
            "tests/test_storage.py": (
                "from app.storage import backend_name\n"
                "\n"
                "def test_backend():\n"
                "    assert backend_name() == 'memory'\n"
            ),
            "tests/test_other.py": (
                "from app.other import ping\n\ndef test_ping():\n    assert ping() == 'pong'\n"
            ),
        },
    )

    result = run_watch(tmp_path)
    assert result.pytest_exit_code == 0

    storage_reads = [r for r in result.reads if r.name == "STORAGE_BACKEND"]
    assert len(storage_reads) == 1
    sr = storage_reads[0]
    assert sr.import_time is True
    assert sr.file == "app/storage.py"
    assert sr.line == 3
    assert sr.value == "memory"

    assert "app/storage.py" in result.module_importers
    assert "tests/test_storage.py" in result.module_importers["app/storage.py"]
    assert "tests/test_other.py" not in result.module_importers["app/storage.py"]


def test_watch_records_pydantic_settings_reads(tmp_path: Path) -> None:
    _write_project(
        tmp_path,
        {
            "app/settings.py": (
                "from typing import Literal\n"
                "from pydantic_settings import BaseSettings, SettingsConfigDict\n"
                "\n"
                "class AppSettings(BaseSettings):\n"
                "    model_config = SettingsConfigDict(env_prefix='MYAPP_')\n"
                "    log_format: Literal['plain', 'json'] = 'plain'\n"
            ),
            "tests/test_settings.py": (
                "from app.settings import AppSettings\n"
                "\n"
                "def test_default_format():\n"
                "    cfg = AppSettings()\n"
                "    assert cfg.log_format == 'plain'\n"
            ),
        },
    )

    result = run_watch(tmp_path)
    assert result.pytest_exit_code == 0

    reads = [r for r in result.reads if r.name == "MYAPP_LOG_FORMAT"]
    assert len(reads) == 1
    read = reads[0]
    assert read.value == "plain"
    assert read.file == "app/settings.py"
    assert read.test_nodeid == "tests/test_settings.py::test_default_format"
    assert read.source_api == "pydantic_settings"


def test_watch_records_test_env_writes_excluding_teardown(tmp_path: Path) -> None:
    _write_project(
        tmp_path,
        {
            "app/cache.py": (
                "import os\n"
                "def get_cache() -> str:\n"
                "    return os.getenv('CACHE_BACKEND', 'memory')\n"
            ),
            "tests/test_cache.py": (
                "from app.cache import get_cache\n"
                "\n"
                "def test_sets_own_var(monkeypatch):\n"
                "    monkeypatch.setenv('CACHE_BACKEND', 'memory')\n"
                "    assert get_cache() == 'memory'\n"
            ),
        },
    )

    result = run_watch(tmp_path)
    assert result.pytest_exit_code == 0

    call_writes = [
        w
        for w in result.writes
        if w.name == "CACHE_BACKEND"
        and w.test_nodeid == "tests/test_cache.py::test_sets_own_var"
        and w.phase in {"setup", "call"}
    ]
    assert len(call_writes) >= 1


def test_watch_redacts_sensitive_values_before_disk_write(tmp_path: Path) -> None:
    _write_project(
        tmp_path,
        {
            "app/secret.py": (
                "import os\n"
                "def get_key() -> str:\n"
                "    return os.getenv('STRIPE_API_KEY', 'sk_live_supersecret123456')\n"
            ),
            "tests/test_secret.py": (
                "from app.secret import get_key\n"
                "def test_key():\n"
                "    assert get_key().startswith('sk_live_')\n"
            ),
        },
    )

    trace_file = tmp_path / "trace.json"
    result = run_watch(tmp_path, trace_output_path=trace_file)
    assert result.pytest_exit_code == 0

    raw_disk = trace_file.read_text(encoding="utf-8")
    assert "sk_live_supersecret123456" not in raw_disk
    reads = [r for r in result.reads if r.name == "STRIPE_API_KEY"]
    assert len(reads) == 1
    assert reads[0].redacted is True
    assert reads[0].value == "<redacted>"


def test_watch_does_not_change_test_results(tmp_path: Path) -> None:
    _write_project(
        tmp_path,
        {
            "app/calc.py": (
                "import os\ndef mode() -> str:\n    return os.getenv('CALC_MODE', 'fast')\n"
            ),
            "tests/test_calc.py": (
                "import pytest\n"
                "from app.calc import mode\n"
                "\n"
                "def test_pass():\n"
                "    assert mode() == 'fast'\n"
                "\n"
                "def test_expected_fail():\n"
                "    assert mode() == 'slow'\n"
                "\n"
                "@pytest.mark.skip(reason='demo skip')\n"
                "def test_skip():\n"
                "    assert True\n"
            ),
        },
    )

    plain = subprocess.run(
        [sys.executable, "-m", "pytest", "-q"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    watched = run_watch(tmp_path)
    assert watched.pytest_exit_code == plain.returncode
    assert watched.test_outcomes == {
        "tests/test_calc.py::test_pass": "passed",
        "tests/test_calc.py::test_expected_fail": "failed",
        "tests/test_calc.py::test_skip": "skipped",
    }


def test_watch_supports_environ_getitem_and_contains_without_duplicates(tmp_path: Path) -> None:
    _write_project(
        tmp_path,
        {
            "app/flags.py": (
                "import os\n"
                "def check_flags() -> tuple[bool, str]:\n"
                "    has_x = 'FEATURE_X' in os.environ\n"
                "    val = os.environ['APP_TIER'] if 'APP_TIER' in os.environ else 'free'\n"
                "    return has_x, val\n"
            ),
            "tests/test_flags.py": (
                "from app.flags import check_flags\n"
                "def test_flags(monkeypatch):\n"
                "    monkeypatch.setenv('APP_TIER', 'pro')\n"
                "    assert check_flags() == (False, 'pro')\n"
            ),
        },
    )

    result = run_watch(tmp_path)
    assert result.pytest_exit_code == 0
    feature_reads = [r for r in result.reads if r.name == "FEATURE_X"]
    assert len(feature_reads) == 1
    assert feature_reads[0].is_set is False
    assert feature_reads[0].source_api == "os.environ in"

    tier_reads = [r for r in result.reads if r.name == "APP_TIER"]
    assert len(tier_reads) == 2
    assert {r.source_api for r in tier_reads} == {"os.environ in", "os.environ[]"}
    assert all(r.value == "pro" for r in tier_reads)


def test_watch_does_not_inject_extra_frame_into_import_errors(tmp_path: Path) -> None:
    """Regression test: frameworks like Flask inspect tb.tb_next on ImportError."""
    _write_project(
        tmp_path,
        {
            "app/loader.py": (
                "import sys\n"
                "def try_import_missing() -> bool:\n"
                "    try:\n"
                "        __import__('definitely_nonexistent_module_xyz')\n"
                "    except ImportError:\n"
                "        tb = sys.exc_info()[2]\n"
                "        assert tb is not None\n"
                "        return tb.tb_next is None\n"
                "    return False\n"
            ),
            "tests/test_loader.py": (
                "from app.loader import try_import_missing\n"
                "def test_missing_module_traceback_depth():\n"
                "    assert try_import_missing() is True\n"
            ),
        },
    )

    result = run_watch(tmp_path)
    assert result.pytest_exit_code == 0
    assert result.test_outcomes == {
        "tests/test_loader.py::test_missing_module_traceback_depth": "passed",
    }
