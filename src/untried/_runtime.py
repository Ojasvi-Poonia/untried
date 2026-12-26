"""Runtime environment interception installed inside watched and trial pytest subprocesses."""

from __future__ import annotations

import importlib
import importlib.util
import inspect
import os
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import Enum
from functools import lru_cache
from pathlib import Path
from types import FrameType
from typing import Any

from untried.config import path_excluded
from untried.safety import sanitize_value

_UNTRIED_PKG_DIR = Path(__file__).resolve().parent
_SKIP_PARTS: frozenset[str] = frozenset(
    {
        ".venv",
        "venv",
        "site-packages",
        "dist-packages",
        "__pycache__",
        ".tox",
        ".nox",
        ".eggs",
    }
)
_SENTINEL: Any = object()


@dataclass
class RuntimeState:
    """Mutable state collected inside a single pytest subprocess."""

    project_root: Path
    exclude_paths: tuple[str, ...] = ()
    current_nodeid: str | None = None
    current_phase: str = "import"
    reads: list[dict[str, Any]] = field(default_factory=list)
    writes: list[dict[str, Any]] = field(default_factory=list)
    test_outcomes: dict[str, str] = field(default_factory=dict)
    collected_tests: list[str] = field(default_factory=list)
    failure_details: dict[str, dict[str, Any]] = field(default_factory=dict)
    collection_errors: list[dict[str, Any]] = field(default_factory=list)
    _in_hook: bool = False
    _pydantic_patched: bool = False


_STATE: RuntimeState | None = None
_INSTALLED = False

# Raw unpatched references captured at import time before installation.
_RAW_GETITEM: Any = os._Environ.__getitem__
_RAW_SETITEM: Any = os._Environ.__setitem__
_RAW_DELITEM: Any = os._Environ.__delitem__
_RAW_CONTAINS: Any = os._Environ.__contains__
_RAW_GETENV: Any = os.getenv


def get_state() -> RuntimeState | None:
    """Return the active RuntimeState if runtime hooks are installed."""
    return _STATE


def _is_test_rel_path(rel_posix: str) -> bool:
    parts = rel_posix.split("/")
    filename = parts[-1]
    if filename == "conftest.py" or filename.startswith("test_") or filename.endswith("_test.py"):
        return True
    return any(part in {"tests", "test"} for part in parts[:-1])


@lru_cache(maxsize=4096)
def classify_source_file(filename: str, root_str: str) -> tuple[bool, bool, str]:
    """Classify a code filename relative to project_root.

    Returns ``(in_project, is_test_file, rel_posix_path)``.
    """
    if not filename or filename.startswith("<"):
        return False, False, filename
    try:
        resolved = Path(filename).resolve()
    except OSError:
        return False, False, filename

    if resolved == _UNTRIED_PKG_DIR or _UNTRIED_PKG_DIR in resolved.parents:
        return False, False, filename

    root = Path(root_str)
    try:
        rel = resolved.relative_to(root)
    except ValueError:
        return False, False, filename

    if any(part in _SKIP_PARTS for part in rel.parts):
        return False, False, filename

    rel_posix = rel.as_posix()
    return True, _is_test_rel_path(rel_posix), rel_posix


def _is_wrapper_frame(frame: FrameType) -> bool:
    filename = frame.f_code.co_filename
    if not filename or filename.startswith("<"):
        return True
    base = os.path.basename(filename)
    if base in {"os.py", "_collections_abc.py", "abc.py"}:
        return True
    try:
        resolved = Path(filename).resolve()
    except OSError:
        return False
    return resolved == _UNTRIED_PKG_DIR or _UNTRIED_PKG_DIR in resolved.parents


def _find_immediate_project_caller(
    root_str: str,
    *,
    allow_test_file: bool = False,
) -> tuple[str, int, bool] | None:
    """Inspect the immediate non-wrapper caller frame.

    Returns ``(rel_path, line, is_module_level)`` only when the immediate caller
    itself is project code (never stdlib or third-party packages).
    """
    frame: FrameType | None = sys._getframe(2)
    while frame is not None and _is_wrapper_frame(frame):
        frame = frame.f_back
    if frame is None:
        return None
    in_project, is_test, rel_path = classify_source_file(frame.f_code.co_filename, root_str)
    if not in_project:
        return None
    if is_test and not allow_test_file:
        return None
    is_module_level = frame.f_code.co_name == "<module>"
    return rel_path, frame.f_lineno, is_module_level


def _find_nearest_project_frame(root_str: str) -> tuple[str, int] | None:
    """Walk up the call stack to locate the nearest frame inside the project."""
    frame: FrameType | None = sys._getframe(2)
    while frame is not None:
        in_project, _is_test, rel_path = classify_source_file(frame.f_code.co_filename, root_str)
        if in_project:
            return rel_path, frame.f_lineno
        frame = frame.f_back
    return None


def _record_read(
    name: str,
    value: Any,
    *,
    is_set: bool,
    source_api: str,
    location: tuple[str, int, bool] | None = None,
) -> None:
    state = _STATE
    if state is None or state._in_hook:
        return
    if not name or name.startswith("UNTRIED_"):
        return

    state._in_hook = True
    try:
        loc = location
        if loc is None:
            loc = _find_immediate_project_caller(str(state.project_root), allow_test_file=False)
        if loc is None:
            return
        rel_path, line, is_module_level = loc
        if path_excluded(rel_path, state.exclude_paths):
            return

        str_val: str | None = None if value is None else str(value)
        safe_val, sens_reason = sanitize_value(name, str_val)
        import_time = state.current_nodeid is None or is_module_level

        state.reads.append(
            {
                "name": name,
                "value": safe_val,
                "is_set": is_set,
                "file": rel_path,
                "line": line,
                "test_nodeid": state.current_nodeid,
                "import_time": import_time,
                "source_api": source_api,
                "redacted": sens_reason is not None,
            }
        )
    finally:
        state._in_hook = False


def _record_write(name: str, action: str) -> None:
    state = _STATE
    if state is None or state._in_hook:
        return
    if not name or name.startswith("UNTRIED_"):
        return
    if state.current_nodeid is None or state.current_phase not in {"setup", "call"}:
        return

    state._in_hook = True
    try:
        loc = _find_nearest_project_frame(str(state.project_root))
        rel_path, line = loc if loc is not None else ("<unknown>", 0)
        state.writes.append(
            {
                "name": name,
                "action": action,
                "test_nodeid": state.current_nodeid,
                "phase": state.current_phase,
                "file": rel_path,
                "line": line,
            }
        )
    finally:
        state._in_hook = False


def _wrapped_getenv(key: str, default: Any = None) -> Any:
    try:
        value = _RAW_GETITEM(os.environ, key)
        is_set = True
    except KeyError:
        value = default
        is_set = False
    if isinstance(key, str):
        _record_read(key, value, is_set=is_set, source_api="os.getenv")
    return value


def _wrapped_getitem(self: Any, key: Any) -> Any:
    try:
        value = _RAW_GETITEM(self, key)
    except KeyError:
        if self is os.environ and isinstance(key, str):
            _record_read(key, None, is_set=False, source_api="os.environ[]")
        raise
    if self is os.environ and isinstance(key, str):
        _record_read(key, value, is_set=True, source_api="os.environ[]")
    return value


def _wrapped_get(self: Any, key: Any, default: Any = None) -> Any:
    try:
        value = _RAW_GETITEM(self, key)
        is_set = True
    except KeyError:
        value = default
        is_set = False
    if self is os.environ and isinstance(key, str):
        _record_read(key, value, is_set=is_set, source_api="os.environ.get")
    return value


def _wrapped_contains(self: Any, key: Any) -> bool:
    try:
        value: Any = _RAW_GETITEM(self, key)
        present = True
    except KeyError:
        value = None
        present = False
    if self is os.environ and isinstance(key, str):
        _record_read(key, value, is_set=present, source_api="os.environ in")
    return present


def _wrapped_setitem(self: Any, key: Any, value: Any) -> None:
    _RAW_SETITEM(self, key, value)
    if self is os.environ and isinstance(key, str):
        _record_write(key, "set")


def _wrapped_delitem(self: Any, key: Any) -> None:
    _RAW_DELITEM(self, key)
    if self is os.environ and isinstance(key, str):
        _record_write(key, "delete")


def _wrapped_pop(self: Any, key: Any, default: Any = _SENTINEL) -> Any:
    try:
        value = _RAW_GETITEM(self, key)
    except KeyError:
        if self is os.environ and isinstance(key, str):
            _record_read(
                key,
                None if default is _SENTINEL else default,
                is_set=False,
                source_api="os.environ.pop",
            )
        if default is _SENTINEL:
            raise
        return default
    _RAW_DELITEM(self, key)
    if self is os.environ and isinstance(key, str):
        _record_read(key, value, is_set=True, source_api="os.environ.pop")
        _record_write(key, "pop")
    return value


def _wrapped_setdefault(self: Any, key: Any, default: Any = None) -> Any:
    try:
        value = _RAW_GETITEM(self, key)
        is_set = True
    except KeyError:
        _RAW_SETITEM(self, key, default)
        value = default
        is_set = False
        if self is os.environ and isinstance(key, str):
            _record_write(key, "setdefault")
    if self is os.environ and isinstance(key, str):
        _record_read(key, value, is_set=is_set, source_api="os.environ.setdefault")
    return value


def _stringify_pydantic_default(field_info: Any) -> str | None:
    default = getattr(field_info, "default", None)
    if default is None:
        return None
    if type(default).__name__ == "PydanticUndefinedType":
        return None
    if isinstance(default, bool):
        return "true" if default else "false"
    if isinstance(default, Enum):
        return str(default.value)
    if isinstance(default, (str, int, float)):
        return str(default)
    return None


def _patch_pydantic_settings() -> None:
    state = _STATE
    if state is None or state._pydantic_patched:
        return
    sources_mod = sys.modules.get("pydantic_settings.sources")
    if sources_mod is None:
        return
    env_source_cls = getattr(sources_mod, "EnvSettingsSource", None)
    if env_source_cls is None:
        return
    original_get_field_value: Callable[..., Any] = env_source_cls.get_field_value

    def _wrapped_get_field_value(self: Any, field: Any, field_name: str) -> Any:
        result = original_get_field_value(self, field, field_name)
        cur_state = _STATE
        if cur_state is None or cur_state._in_hook:
            return result
        # Skip DotEnvSettingsSource (config files are out of scope for v0.1).
        if type(self).__name__ != "EnvSettingsSource":
            return result

        settings_cls = getattr(self, "settings_cls", None)
        if settings_cls is None:
            return result
        try:
            src_file = inspect.getsourcefile(settings_cls)
            line = inspect.getsourcelines(settings_cls)[1]
        except (OSError, TypeError):
            return result
        if not src_file:
            return result

        in_project, is_test, rel_path = classify_source_file(src_file, str(cur_state.project_root))
        if not in_project or is_test:
            return result

        env_val, _field_key, _is_complex = result
        case_sensitive = bool(getattr(self, "case_sensitive", False))

        chosen_env_name: str | None = None
        try:
            extracted = list(self._extract_field_info(field, field_name))
        except Exception:
            extracted = []

        if extracted:
            env_vars = getattr(self, "env_vars", {})
            for _fk, candidate_env_name, _vc in extracted:
                if env_vars.get(candidate_env_name) is not None:
                    chosen_env_name = str(candidate_env_name)
                    break
            if chosen_env_name is None:
                chosen_env_name = str(extracted[0][1])

        if not chosen_env_name:
            prefix = str(getattr(self, "env_prefix", ""))
            chosen_env_name = f"{prefix}{field_name}"

        canonical_name = chosen_env_name if case_sensitive else chosen_env_name.upper()
        is_set = env_val is not None
        observed_val = str(env_val) if is_set else _stringify_pydantic_default(field)

        is_module_level = cur_state.current_nodeid is None
        _record_read(
            canonical_name,
            observed_val,
            is_set=is_set,
            source_api="pydantic_settings",
            location=(rel_path, line, is_module_level),
        )
        return result

    env_source_cls.get_field_value = _wrapped_get_field_value
    state._pydantic_patched = True


def _maybe_patch_pydantic_settings() -> None:
    """Eagerly patch pydantic_settings if installed, avoiding builtins.__import__ hooks."""
    state = _STATE
    if state is None or state._pydantic_patched:
        return
    if "pydantic_settings.sources" not in sys.modules:
        if importlib.util.find_spec("pydantic_settings") is None:
            return
        try:
            importlib.import_module("pydantic_settings.sources")
        except Exception:
            return
    _patch_pydantic_settings()


def install_runtime_hooks(project_root: Path) -> RuntimeState:
    """Install os.environ, os.getenv, and pydantic-settings runtime hooks."""
    global _STATE, _INSTALLED
    state = RuntimeState(project_root=project_root.resolve())
    _STATE = state

    if not _INSTALLED:
        environ_cls: Any = os._Environ
        os.getenv = _wrapped_getenv
        environ_cls.__getitem__ = _wrapped_getitem
        environ_cls.get = _wrapped_get
        environ_cls.__contains__ = _wrapped_contains
        environ_cls.__setitem__ = _wrapped_setitem
        environ_cls.__delitem__ = _wrapped_delitem
        environ_cls.pop = _wrapped_pop
        environ_cls.setdefault = _wrapped_setdefault
        _INSTALLED = True

    _maybe_patch_pydantic_settings()
    return state
