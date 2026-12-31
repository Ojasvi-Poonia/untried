from __future__ import annotations

from pathlib import Path

import pytest

from untried.compare import analyze_project, compare_watch_and_static
from untried.models import EnvReadEvent, WatchResult


def _write_project(root: Path, files: dict[str, str]) -> None:
    for rel_path, content in files.items():
        path = root / rel_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")


def test_extracts_from_comparisons_and_dict_lookup(tmp_path: Path) -> None:
    _write_project(
        tmp_path,
        {
            "src/billing.py": (
                "import os\n"
                "\n"
                "FEES = {'sandbox': 0, 'staging': 1}\n"
                "\n"
                "def charge() -> tuple[int, str]:\n"
                "    mode = os.getenv('PAYMENT_MODE', 'sandbox')\n"
                "    fee = FEES[mode]\n"
                "    label = 'LIVE' if mode == 'live' else 'TEST'\n"
                "    return fee, label\n"
            ),
        },
    )

    domains = analyze_project(tmp_path)
    assert "PAYMENT_MODE" in domains
    dom = domains["PAYMENT_MODE"]
    assert dom.domain_known is True
    assert set(dom.values) == {"sandbox", "staging", "live"}
    assert dom.default_value == "sandbox"


def test_extracts_from_in_membership_and_normalized_calls(tmp_path: Path) -> None:
    _write_project(
        tmp_path,
        {
            "src/env.py": (
                "import os\n"
                "\n"
                "def is_prod() -> bool:\n"
                "    env = os.environ.get('DEPLOY_ENV', 'dev').strip().lower()\n"
                "    if env in ('prod', 'production'):\n"
                "        return True\n"
                "    return env != 'local'\n"
            ),
        },
    )

    domains = analyze_project(tmp_path)
    dom = domains["DEPLOY_ENV"]
    assert dom.domain_known is True
    assert set(dom.values) == {"dev", "prod", "production", "local"}


@pytest.mark.parametrize(
    "collection", ["['a', 'b']", "('a', 'b')", "{'a', 'b'}", "frozenset({'a', 'b'})"]
)
def test_named_membership_collection(tmp_path: Path, collection: str) -> None:
    _write_project(
        tmp_path,
        {
            "src/modes.py": (
                "import os\n"
                f"ALLOWED = {collection}\n"
                "def allowed() -> bool:\n"
                "    return os.getenv('MODE', 'a').lower() in ALLOWED\n"
            )
        },
    )
    dom = analyze_project(tmp_path)["MODE"]
    assert dom.domain_known is True
    assert set(dom.values) == {"a", "b"}
    assert dom.default_value == "a"
    assert dom.case_normalizers == (("lower",),)
    assert all(e.line == 4 and e.kind == "comparison" for e in dom.evidence)


def test_named_membership_collection_local_annotated(tmp_path: Path) -> None:
    _write_project(
        tmp_path,
        {
            "src/modes.py": (
                "import os\n"
                "def allowed() -> bool:\n"
                "    choices: tuple[str, ...] = ('a', 'b')\n"
                "    return os.getenv('MODE') not in choices\n"
            )
        },
    )
    assert set(analyze_project(tmp_path)["MODE"].values) == {"a", "b"}


@pytest.mark.parametrize(
    "suffix",
    [
        "ALLOWED = ['c']\n",
        "if enabled:\n    ALLOWED = ['c']\n",
        "ALLOWED += ['c']\n",
        "ALLOWED.append('c')\n",
        "ALLOWED[0] = 'c'\n",
        "alias = ALLOWED\nalias.append('c')\n",
        "def replace(ALLOWED):\n    return ALLOWED\n",
    ],
)
def test_named_membership_collection_ambiguous_binding(tmp_path: Path, suffix: str) -> None:
    _write_project(
        tmp_path,
        {
            "src/modes.py": (
                "import os\n"
                "ALLOWED = ['a', 'b']\n"
                f"{suffix}"
                "if os.getenv('MODE') in ALLOWED:\n    pass\n"
            )
        },
    )
    assert analyze_project(tmp_path)["MODE"].domain_known is False


def test_named_membership_collection_conditional_assignment(tmp_path: Path) -> None:
    _write_project(
        tmp_path,
        {
            "src/modes.py": (
                "import os\n"
                "if enabled:\n    ALLOWED = ['a', 'b']\n"
                "if os.getenv('MODE') in ALLOWED:\n    pass\n"
            )
        },
    )
    assert analyze_project(tmp_path)["MODE"].domain_known is False


def test_extracts_from_match_statement(tmp_path: Path) -> None:
    _write_project(
        tmp_path,
        {
            "src/storage.py": (
                "import os\n"
                "\n"
                "BACKEND = os.getenv('STORAGE_BACKEND', 'memory')\n"
                "\n"
                "def open_store() -> str:\n"
                "    match BACKEND:\n"
                "        case 'memory':\n"
                "            return 'mem'\n"
                "        case 'disk' | 's3':\n"
                "            return 'ext'\n"
                "        case _:\n"
                "            raise ValueError(BACKEND)\n"
            ),
        },
    )

    domains = analyze_project(tmp_path)
    dom = domains["STORAGE_BACKEND"]
    assert dom.domain_known is True
    assert set(dom.values) == {"memory", "disk", "s3"}


def test_match_statement_preserves_subject_case_normalizer(tmp_path: Path) -> None:
    _write_project(
        tmp_path,
        {
            "src/modes.py": (
                "import os\n"
                "LOWER_MODE = os.getenv('LOWER_MODE', 'a')\n"
                "RAW_MODE = os.getenv('RAW_MODE', 'a')\n"
                "match LOWER_MODE.lower():\n"
                "    case 'a': pass\n"
                "    case 'b': pass\n"
                "match RAW_MODE:\n"
                "    case 'a': pass\n"
                "    case 'b': pass\n"
            ),
        },
    )

    domains = analyze_project(tmp_path)
    assert set(domains["LOWER_MODE"].values) == {"a", "b"}
    assert domains["LOWER_MODE"].case_normalizers == (("lower",),)
    assert domains["RAW_MODE"].case_normalizers == ()


def test_extracts_from_enum_and_literal(tmp_path: Path) -> None:
    _write_project(
        tmp_path,
        {
            "src/modes.py": (
                "import os\n"
                "from enum import Enum\n"
                "from typing import Literal\n"
                "\n"
                "class ColorMode(str, Enum):\n"
                "    AUTO = 'auto'\n"
                "    ALWAYS = 'always'\n"
                "    NEVER = 'never'\n"
                "\n"
                "def get_color() -> ColorMode:\n"
                "    raw = os.getenv('COLOR_MODE', 'auto')\n"
                "    return ColorMode(raw)\n"
                "\n"
                "def get_format() -> str:\n"
                "    fmt: Literal['text', 'json', 'yaml'] = os.getenv('OUTPUT_FMT', 'text')\n"
                "    return fmt\n"
            ),
        },
    )

    domains = analyze_project(tmp_path)
    assert domains["COLOR_MODE"].domain_known is True
    assert set(domains["COLOR_MODE"].values) == {"auto", "always", "never"}

    assert domains["OUTPUT_FMT"].domain_known is True
    assert set(domains["OUTPUT_FMT"].values) == {"text", "json", "yaml"}


def test_extracts_from_pydantic_settings_and_attribute_usage(tmp_path: Path) -> None:
    _write_project(
        tmp_path,
        {
            "src/settings.py": (
                "from enum import Enum\n"
                "from typing import Literal\n"
                "from pydantic import Field\n"
                "from pydantic_settings import BaseSettings, SettingsConfigDict\n"
                "\n"
                "class CacheDriver(str, Enum):\n"
                "    MEM = 'memory'\n"
                "    REDIS = 'redis'\n"
                "\n"
                "class Settings(BaseSettings):\n"
                "    model_config = SettingsConfigDict(env_prefix='APP_')\n"
                "    log_format: Literal['plain', 'json'] = 'plain'\n"
                "    cache: CacheDriver = CacheDriver.MEM\n"
                "    debug: bool = False\n"
                "    region: str = Field(default='us', alias='CUSTOM_REGION')\n"
                "    workers: int = 4\n"
                "\n"
                "def check_region(cfg: Settings) -> bool:\n"
                "    return cfg.region == 'eu'\n"
            ),
        },
    )

    domains = analyze_project(tmp_path)
    assert set(domains["APP_LOG_FORMAT"].values) == {"plain", "json"}
    assert domains["APP_LOG_FORMAT"].domain_known is True

    assert set(domains["APP_CACHE"].values) == {"memory", "redis"}
    assert domains["APP_CACHE"].domain_known is True

    assert set(domains["APP_DEBUG"].values) == {"true", "false"}
    assert domains["APP_DEBUG"].domain_known is True

    assert set(domains["CUSTOM_REGION"].values) == {"us", "eu"}
    assert domains["CUSTOM_REGION"].domain_known is True

    # Unconstrained int field must be reported as unknown, never guessed.
    assert domains["APP_WORKERS"].domain_known is False
    assert domains["APP_WORKERS"].values == ()


def test_unknown_domain_is_never_guessed(tmp_path: Path) -> None:
    _write_project(
        tmp_path,
        {
            "src/misc.py": (
                "import os\n"
                "\n"
                "def banner() -> str:\n"
                "    prefix = os.getenv('APP_BANNER', 'hello')\n"
                "    return f'[{prefix}]'\n"
                "\n"
                "def has_flag() -> bool:\n"
                "    return bool(os.getenv('SOME_TOGGLE'))\n"
            ),
        },
    )

    domains = analyze_project(tmp_path)
    assert domains["APP_BANNER"].domain_known is False
    assert domains["APP_BANNER"].values == ()
    assert domains["SOME_TOGGLE"].domain_known is False
    assert domains["SOME_TOGGLE"].values == ()


def test_cross_module_constant_and_getter_propagation(tmp_path: Path) -> None:
    _write_project(
        tmp_path,
        {
            "src/cfg.py": (
                "import os\n"
                "ENGINE = os.getenv('SEARCH_ENGINE', 'bm25')\n"
                "\n"
                "def current_tier() -> str:\n"
                "    return os.getenv('PLAN_TIER', 'free')\n"
            ),
            "src/search.py": (
                "from src.cfg import ENGINE, current_tier\n"
                "\n"
                "def run_search() -> str:\n"
                "    if ENGINE == 'vector':\n"
                "        return 'vec'\n"
                "    if current_tier() == 'enterprise':\n"
                "        return 'ent'\n"
                "    return 'default'\n"
            ),
        },
    )

    domains = analyze_project(tmp_path)
    assert domains["SEARCH_ENGINE"].domain_known is True
    assert set(domains["SEARCH_ENGINE"].values) == {"bm25", "vector"}
    assert domains["PLAN_TIER"].domain_known is True
    assert set(domains["PLAN_TIER"].values) == {"free", "enterprise"}


def test_compare_watch_and_static_computes_untried_values(tmp_path: Path) -> None:
    _write_project(
        tmp_path,
        {
            "src/billing.py": (
                "import os\n"
                "FEES = {'sandbox': 0}\n"
                "def fee() -> tuple[int, str]:\n"
                "    mode = os.getenv('PAYMENT_MODE', 'sandbox')\n"
                "    return FEES[mode], ('LIVE' if mode == 'live' else 'TEST')\n"
            ),
        },
    )
    domains = analyze_project(tmp_path)
    watch = WatchResult(
        pytest_exit_code=0,
        test_outcomes={"tests/test_billing.py::test_fee": "passed"},
        collected_tests=("tests/test_billing.py::test_fee",),
        reads=(
            EnvReadEvent(
                name="PAYMENT_MODE",
                value="sandbox",
                is_set=False,
                file="src/billing.py",
                line=4,
                test_nodeid="tests/test_billing.py::test_fee",
                import_time=False,
                source_api="os.getenv",
                redacted=False,
            ),
        ),
        writes=(),
        module_importers={"src/billing.py": ("tests/test_billing.py",)},
        duration_seconds=0.1,
    )

    reports = compare_watch_and_static(watch, domains, safe_to_try=["PAYMENT_MODE"])
    assert len(reports) == 1
    rep = reports[0]
    assert rep.name == "PAYMENT_MODE"
    assert rep.domain_known is True
    assert rep.observed_values == ("sandbox",)
    assert rep.untried_values == ("live",)
    assert rep.safe_to_try is True
    assert rep.sensitive is False


@pytest.mark.parametrize(
    ("source", "observed", "candidate", "untried"),
    [
        (
            "mode = os.getenv('EXAMPLE_MODE', 'false')\n"
            "enabled = mode.strip().lower() not in {'false', 'no'}\n",
            "False",
            "false",
            ("no",),
        ),
        (
            "mode = os.getenv('EXAMPLE_MODE', 'OFF').upper()\nenabled = 'OFF' != mode\n",
            "Off",
            "OFF",
            (),
        ),
        (
            "ready = os.getenv('EXAMPLE_MODE', 'strasse').casefold() == 'strasse'\n",
            "Straße",
            "strasse",
            (),
        ),
        (
            "ready = os.getenv('EXAMPLE_MODE', 'strasse').lower() == 'strasse'\n",
            "Straße",
            "strasse",
            ("strasse",),
        ),
        (
            "ready = os.getenv('EXAMPLE_MODE', 'ß').upper().lower() == 'ß'\n",
            "ẞ",
            "ß",
            ("ß",),
        ),
        (
            "ready = os.getenv('EXAMPLE_MODE', 'false') == 'false'\n",
            "False",
            "false",
            ("false",),
        ),
        (
            "mode = os.getenv('EXAMPLE_MODE', 'false')\n"
            "normalized = mode.lower() == 'false'\n"
            "raw = mode == 'false'\n",
            "False",
            "false",
            ("false",),
        ),
    ],
)
def test_compare_watch_respects_comparison_case(
    tmp_path: Path, source: str, observed: str, candidate: str, untried: tuple[str, ...]
) -> None:
    _write_project(tmp_path, {"src/config.py": "import os\n" + source})
    domains = analyze_project(tmp_path)
    watch = WatchResult(
        pytest_exit_code=0,
        test_outcomes={},
        collected_tests=(),
        reads=(
            EnvReadEvent(
                name="EXAMPLE_MODE",
                value=observed,
                is_set=True,
                file="src/config.py",
                line=2,
                test_nodeid=None,
                import_time=True,
                source_api="os.getenv",
                redacted=False,
            ),
        ),
        writes=(),
        module_importers={},
        duration_seconds=0.1,
    )

    (report,) = compare_watch_and_static(watch, domains)
    assert report.observed_values == (observed,)
    assert candidate in report.candidate_values
    assert report.untried_values == untried


def test_extracts_through_environ_aliases(tmp_path: Path) -> None:
    _write_project(
        tmp_path,
        {
            "src/console.py": (
                "import os\n"
                "from collections.abc import Mapping\n"
                "\n"
                "class Console:\n"
                "    _environ: Mapping[str, str] = os.environ\n"
                "\n"
                "    def detect(self) -> bool:\n"
                "        color = self._environ.get('COLORTERM', '').strip().lower()\n"
                "        if color in ('truecolor', '24bit'):\n"
                "            return True\n"
                "        environ = self._environ\n"
                "        tty = environ.get('TTY_COMPATIBLE', '')\n"
                "        return tty == '1' or tty == '0'\n"
            ),
        },
    )

    domains = analyze_project(tmp_path)
    assert domains["COLORTERM"].domain_known is True
    assert set(domains["COLORTERM"].values) == {"", "truecolor", "24bit"}
    assert domains["TTY_COMPATIBLE"].domain_known is True
    assert set(domains["TTY_COMPATIBLE"].values) == {"", "0", "1"}
