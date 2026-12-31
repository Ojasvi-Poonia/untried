"""Step 2 (Compare): static AST analysis for finite candidate setting values."""

from __future__ import annotations

import ast
import os
from collections import defaultdict
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from untried.models import (
    CandidateEvidence,
    EnvReadEvent,
    SettingReport,
    SourceLocation,
    StaticDomain,
    WatchResult,
)
from untried.safety import REDACTED, classify_sensitivity

_IGNORED_DIRS: frozenset[str] = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        ".venv",
        "venv",
        "__pycache__",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        ".tox",
        ".nox",
        ".untried",
        "node_modules",
        "build",
        "dist",
        "docs",
        "tests",
        "test",
    }
)

_ENUM_BASES: frozenset[str] = frozenset({"Enum", "StrEnum", "IntEnum", "Flag", "IntFlag"})
_STRING_NORMALIZERS: frozenset[str] = frozenset(
    {"lower", "upper", "strip", "lstrip", "rstrip", "casefold", "title"}
)
_CASE_NORMALIZERS = frozenset({"lower", "upper", "casefold"})
_NORMALIZERS: dict[str, Callable[[str], str]] = {
    "lower": str.lower,
    "upper": str.upper,
    "casefold": str.casefold,
    "strip": str.strip,
    "lstrip": str.lstrip,
    "rstrip": str.rstrip,
    "title": str.title,
}


@dataclass(frozen=True)
class _EnumInfo:
    name: str
    values: tuple[str, ...]
    names: tuple[str, ...]
    member_values: dict[str, str]


@dataclass(frozen=True)
class _ParsedFile:
    rel_path: str
    module_names: tuple[str, ...]
    tree: ast.Module


@dataclass
class _DomainAccumulator:
    name: str
    evidence: list[CandidateEvidence] = field(default_factory=list)
    read_locations: list[SourceLocation] = field(default_factory=list)
    default_value: str | None = None
    case_normalizers: set[tuple[str, ...] | None] = field(default_factory=set)

    def add_read(self, file: str, line: int, default: str | None = None) -> None:
        loc = SourceLocation(file=file, line=line)
        if loc not in self.read_locations:
            self.read_locations.append(loc)
        if default is not None and self.default_value is None:
            self.default_value = default

    def add_evidence(
        self,
        value: str,
        file: str,
        line: int,
        kind: str,
        case_normalizer: tuple[str, ...] | None = None,
    ) -> None:
        self.evidence.append(CandidateEvidence(value=value, file=file, line=line, kind=kind))
        self.case_normalizers.add(case_normalizer)

    def freeze(self) -> StaticDomain:
        if self.evidence:
            vals = {e.value for e in self.evidence}
            if self.default_value is not None:
                vals.add(self.default_value)
            return StaticDomain(
                name=self.name,
                values=tuple(sorted(vals)),
                domain_known=True,
                evidence=tuple(self.evidence),
                read_locations=tuple(self.read_locations),
                default_value=self.default_value,
                case_normalizers=(
                    tuple(sorted(mode for mode in self.case_normalizers if mode is not None))
                    if None not in self.case_normalizers
                    else ()
                ),
            )
        return StaticDomain(
            name=self.name,
            values=(),
            domain_known=False,
            evidence=(),
            read_locations=tuple(self.read_locations),
            default_value=self.default_value,
        )


@dataclass
class _ProjectIndex:
    enums_by_name: dict[str, _EnumInfo] = field(default_factory=dict)
    enums_by_mod_symbol: dict[tuple[str, str], _EnumInfo] = field(default_factory=dict)
    dicts_by_file: dict[str, dict[str, tuple[str, ...]]] = field(
        default_factory=lambda: defaultdict(dict)
    )
    dicts_by_mod_symbol: dict[tuple[str, str], tuple[str, ...]] = field(default_factory=dict)
    settings_fields: dict[str, dict[str, str]] = field(default_factory=dict)
    settings_by_mod_symbol: dict[tuple[str, str], str] = field(default_factory=dict)
    var_envs_by_mod_symbol: dict[tuple[str, str], str] = field(default_factory=dict)
    getter_envs_by_mod_symbol: dict[tuple[str, str], str] = field(default_factory=dict)
    settings_var_by_mod_symbol: dict[tuple[str, str], str] = field(default_factory=dict)


def _is_test_filename(filename: str) -> bool:
    return (
        filename == "conftest.py" or filename.startswith("test_") or filename.endswith("_test.py")
    )


def _iter_source_files(project_root: Path, source_paths: Sequence[str]) -> list[Path]:
    roots: list[Path]
    if source_paths:
        roots = [
            (Path(p) if Path(p).is_absolute() else (project_root / p)).resolve()
            for p in source_paths
        ]
    else:
        roots = [project_root]

    files: list[Path] = []
    seen: set[Path] = set()
    for scan_root in roots:
        if scan_root.is_file() and scan_root.suffix == ".py":
            if scan_root not in seen:
                seen.add(scan_root)
                files.append(scan_root)
            continue
        if not scan_root.is_dir():
            continue
        for dirpath, dirnames, filenames in os.walk(scan_root):
            dirnames[:] = sorted(
                d for d in dirnames if d not in _IGNORED_DIRS and not d.endswith(".egg-info")
            )
            for fname in sorted(filenames):
                if not fname.endswith(".py") or _is_test_filename(fname):
                    continue
                full = Path(dirpath) / fname
                if full not in seen:
                    seen.add(full)
                    files.append(full)
    return files


def _module_names_for_rel(rel: Path) -> tuple[str, ...]:
    parts = list(rel.with_suffix("").parts)
    if not parts:
        return ()
    if parts[-1] == "__init__":
        parts = parts[:-1]
    if not parts:
        return ()
    names = [".".join(parts)]
    if parts[0] == "src" and len(parts) > 1:
        names.append(".".join(parts[1:]))
    return tuple(names)


def _const_to_str(node: ast.AST) -> str | None:
    if isinstance(node, ast.Constant):
        if isinstance(node.value, bool):
            return "true" if node.value else "false"
        if isinstance(node.value, (str, int, float)):
            return str(node.value)
    return None


def _base_name(node: ast.expr) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return None


def _extract_dict_keys(node: ast.expr) -> tuple[str, ...] | None:
    if isinstance(node, ast.Dict):
        keys: list[str] = []
        for key in node.keys:
            if key is None:
                continue
            val = _const_to_str(key)
            if val is not None:
                keys.append(val)
        return tuple(sorted(set(keys))) if keys else None
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "dict":
        keys = [kw.arg for kw in node.keywords if kw.arg is not None]
        return tuple(sorted(set(keys))) if keys else None
    return None


def _is_environ_expr(
    node: ast.expr,
    *,
    environ_names: set[str],
    environ_attrs: set[str] | frozenset[str] = frozenset(),
) -> bool:
    if (
        isinstance(node, ast.Attribute)
        and isinstance(node.value, ast.Name)
        and node.value.id == "os"
        and node.attr == "environ"
    ):
        return True
    if isinstance(node, ast.Name) and node.id in environ_names:
        return True
    return (
        isinstance(node, ast.Attribute)
        and isinstance(node.value, ast.Name)
        and node.value.id in {"self", "cls"}
        and node.attr in environ_attrs
    )


def _extract_direct_env_read(
    node: ast.expr,
    *,
    getenv_names: set[str],
    environ_names: set[str],
    environ_attrs: set[str] | frozenset[str] = frozenset(),
) -> tuple[str, str | None] | None:
    """Detect direct ``os.getenv`` / ``os.environ`` reads, returning ``(env_name, default)``."""
    # Unwrap `.lower()`, `.strip()`, etc.
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr in _STRING_NORMALIZERS
        and not node.args
    ):
        return _extract_direct_env_read(
            node.func.value,
            getenv_names=getenv_names,
            environ_names=environ_names,
            environ_attrs=environ_attrs,
        )

    # Unwrap `os.getenv("X") or "fallback"`.
    if isinstance(node, ast.BoolOp) and isinstance(node.op, ast.Or) and len(node.values) >= 2:
        inner = _extract_direct_env_read(
            node.values[0],
            getenv_names=getenv_names,
            environ_names=environ_names,
            environ_attrs=environ_attrs,
        )
        if inner is not None:
            env_name, default = inner
            if default is None:
                default = _const_to_str(node.values[1])
            return env_name, default

    # Unwrap `str(os.getenv(...))`.
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "str"
        and len(node.args) == 1
    ):
        return _extract_direct_env_read(
            node.args[0],
            getenv_names=getenv_names,
            environ_names=environ_names,
            environ_attrs=environ_attrs,
        )

    # `os.getenv("VAR", "default")` or `getenv("VAR", "default")`
    if isinstance(node, ast.Call):
        is_getenv = (
            isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "os"
            and node.func.attr == "getenv"
        ) or (isinstance(node.func, ast.Name) and node.func.id in getenv_names)
        if is_getenv and node.args:
            key = _const_to_str(node.args[0])
            if key is not None:
                default = _const_to_str(node.args[1]) if len(node.args) >= 2 else None
                if default is None:
                    for kw in node.keywords:
                        if kw.arg == "default":
                            default = _const_to_str(kw.value)
                return key, default

        # `os.environ.get("VAR", "default")` / `environ.get(...)` / `self._environ.get(...)`
        if isinstance(node.func, ast.Attribute) and node.func.attr in {"get", "pop", "setdefault"}:
            target = node.func.value
            if (
                _is_environ_expr(target, environ_names=environ_names, environ_attrs=environ_attrs)
                and node.args
            ):
                key = _const_to_str(node.args[0])
                if key is not None:
                    default = _const_to_str(node.args[1]) if len(node.args) >= 2 else None
                    if default is None:
                        for kw in node.keywords:
                            if kw.arg == "default":
                                default = _const_to_str(kw.value)
                    return key, default

    # `os.environ["VAR"]` or `environ["VAR"]` or `self._environ["VAR"]`
    if isinstance(node, ast.Subscript):
        target = node.value
        if _is_environ_expr(target, environ_names=environ_names, environ_attrs=environ_attrs):
            key = _const_to_str(node.slice)
            if key is not None:
                return key, None

    return None


def _file_os_aliases(tree: ast.Module) -> tuple[set[str], set[str]]:
    getenv_names: set[str] = set()
    environ_names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "os":
            for alias in node.names:
                local = alias.asname or alias.name
                if alias.name == "getenv":
                    getenv_names.add(local)
                elif alias.name == "environ":
                    environ_names.add(local)
    return getenv_names, environ_names


def _extract_pydantic_model_config(cls_node: ast.ClassDef) -> tuple[str, bool]:
    env_prefix = ""
    case_sensitive = False
    for stmt in cls_node.body:
        if isinstance(stmt, ast.Assign):
            for tgt in stmt.targets:
                if isinstance(tgt, ast.Name) and tgt.id == "model_config":
                    val = stmt.value
                    if isinstance(val, ast.Call):
                        for kw in val.keywords:
                            if kw.arg == "env_prefix":
                                s = _const_to_str(kw.value)
                                if s is not None:
                                    env_prefix = s
                            elif (
                                kw.arg == "case_sensitive"
                                and isinstance(kw.value, ast.Constant)
                                and isinstance(kw.value.value, bool)
                            ):
                                case_sensitive = kw.value.value
                    elif isinstance(val, ast.Dict):
                        for k, v in zip(val.keys, val.values, strict=False):
                            if k is None:
                                continue
                            ks = _const_to_str(k)
                            if ks == "env_prefix":
                                vs = _const_to_str(v)
                                if vs is not None:
                                    env_prefix = vs
                            elif (
                                ks == "case_sensitive"
                                and isinstance(v, ast.Constant)
                                and isinstance(v.value, bool)
                            ):
                                case_sensitive = v.value
        elif isinstance(stmt, ast.ClassDef) and stmt.name == "Config":
            for cfg_stmt in stmt.body:
                if isinstance(cfg_stmt, ast.Assign):
                    for tgt in cfg_stmt.targets:
                        if isinstance(tgt, ast.Name) and tgt.id == "env_prefix":
                            s = _const_to_str(cfg_stmt.value)
                            if s is not None:
                                env_prefix = s
                        elif (
                            isinstance(tgt, ast.Name)
                            and tgt.id == "case_sensitive"
                            and isinstance(cfg_stmt.value, ast.Constant)
                            and isinstance(cfg_stmt.value.value, bool)
                        ):
                            case_sensitive = cfg_stmt.value.value
    return env_prefix, case_sensitive


def _extract_field_alias_and_default(
    value_node: ast.expr | None,
    enums_by_name: dict[str, _EnumInfo],
) -> tuple[tuple[str, ...], str | None]:
    if value_node is None:
        return (), None
    if isinstance(value_node, ast.Call) and _base_name(value_node.func) == "Field":
        aliases: list[str] = []
        default: str | None = None
        if value_node.args:
            default = _expr_to_scalar_or_enum_val(value_node.args[0], enums_by_name)
        for kw in value_node.keywords:
            if kw.arg == "default":
                default = _expr_to_scalar_or_enum_val(kw.value, enums_by_name)
            elif kw.arg in {"alias", "validation_alias"}:
                if isinstance(kw.value, ast.Call) and _base_name(kw.value.func) == "AliasChoices":
                    for arg in kw.value.args:
                        s = _const_to_str(arg)
                        if s is not None:
                            aliases.append(s)
                else:
                    s = _const_to_str(kw.value)
                    if s is not None:
                        aliases.append(s)
        return tuple(aliases), default
    return (), _expr_to_scalar_or_enum_val(value_node, enums_by_name)


def _expr_to_scalar_or_enum_val(
    node: ast.expr,
    enums_by_name: dict[str, _EnumInfo],
) -> str | None:
    scalar = _const_to_str(node)
    if scalar is not None:
        return scalar
    if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
        enum_info = enums_by_name.get(node.value.id)
        if enum_info is not None and node.attr in enum_info.member_values:
            return enum_info.member_values[node.attr]
    if (
        isinstance(node, ast.Attribute)
        and node.attr == "value"
        and isinstance(node.value, ast.Attribute)
        and isinstance(node.value.value, ast.Name)
    ):
        enum_info = enums_by_name.get(node.value.value.id)
        if enum_info is not None and node.value.attr in enum_info.member_values:
            return enum_info.member_values[node.value.attr]
    return None


def _extract_annotation_candidates(
    ann: ast.expr,
    enums_by_name: dict[str, _EnumInfo],
) -> tuple[list[tuple[str, str]], bool]:
    """Return ``([(value, kind), ...], is_known_domain)`` for a type annotation."""
    results: list[tuple[str, str]] = []
    known = False

    if isinstance(ann, ast.BinOp) and isinstance(ann.op, ast.BitOr):
        left_vals, left_known = _extract_annotation_candidates(ann.left, enums_by_name)
        right_vals, right_known = _extract_annotation_candidates(ann.right, enums_by_name)
        results.extend(left_vals)
        results.extend(right_vals)
        return results, left_known or right_known

    if isinstance(ann, ast.Subscript):
        base = _base_name(ann.value)
        if base == "Literal":
            slice_items = ann.slice.elts if isinstance(ann.slice, ast.Tuple) else [ann.slice]
            for elt in slice_items:
                val = _expr_to_scalar_or_enum_val(elt, enums_by_name)
                if val is not None:
                    results.append((val, "literal"))
                    known = True
            return results, known
        if base in {"Optional", "Union", "Annotated"}:
            slice_items = ann.slice.elts if isinstance(ann.slice, ast.Tuple) else [ann.slice]
            for idx, elt in enumerate(slice_items):
                if base == "Annotated" and idx > 0:
                    continue
                sub_vals, sub_known = _extract_annotation_candidates(elt, enums_by_name)
                results.extend(sub_vals)
                known = known or sub_known
            return results, known
        return results, False

    name = _base_name(ann)
    if name == "bool":
        return [("true", "pydantic_bool"), ("false", "pydantic_bool")], True
    if name is not None and name in enums_by_name:
        enum_info = enums_by_name[name]
        return [(v, "enum") for v in enum_info.values], bool(enum_info.values)
    return results, False


def _index_project(
    parsed_files: list[_ParsedFile],
    accumulators: dict[str, _DomainAccumulator],
) -> _ProjectIndex:
    index = _ProjectIndex()

    # Pass 1a: collect enums and constant dicts across all files.
    for pf in parsed_files:
        for node in ast.walk(pf.tree):
            if isinstance(node, ast.ClassDef):
                bases = {_base_name(b) for b in node.bases}
                if bases & _ENUM_BASES:
                    member_map: dict[str, str] = {}
                    for stmt in node.body:
                        if isinstance(stmt, ast.Assign):
                            val = _const_to_str(stmt.value)
                            if val is None:
                                continue
                            for tgt in stmt.targets:
                                if isinstance(tgt, ast.Name) and not tgt.id.startswith("_"):
                                    member_map[tgt.id] = val
                    if member_map:
                        info = _EnumInfo(
                            name=node.name,
                            values=tuple(sorted(set(member_map.values()))),
                            names=tuple(sorted(member_map.keys())),
                            member_values=member_map,
                        )
                        index.enums_by_name[node.name] = info
                        for mod in pf.module_names:
                            index.enums_by_mod_symbol[(mod, node.name)] = info

        # Module-level constant dicts.
        for stmt in pf.tree.body:
            if isinstance(stmt, ast.Assign):
                keys = _extract_dict_keys(stmt.value)
                if keys:
                    for tgt in stmt.targets:
                        if isinstance(tgt, ast.Name):
                            index.dicts_by_file[pf.rel_path][tgt.id] = keys
                            for mod in pf.module_names:
                                index.dicts_by_mod_symbol[(mod, tgt.id)] = keys
            elif isinstance(stmt, ast.AnnAssign) and stmt.value is not None:
                keys = _extract_dict_keys(stmt.value)
                if keys and isinstance(stmt.target, ast.Name):
                    index.dicts_by_file[pf.rel_path][stmt.target.id] = keys
                    for mod in pf.module_names:
                        index.dicts_by_mod_symbol[(mod, stmt.target.id)] = keys

    # Pass 1b: collect BaseSettings subclasses, module-level env constants, and getter functions.
    settings_class_names: set[str] = {"BaseSettings"}
    changed = True
    while changed:
        changed = False
        for pf in parsed_files:
            for node in ast.walk(pf.tree):
                if isinstance(node, ast.ClassDef) and node.name not in settings_class_names:
                    bases = {_base_name(b) for b in node.bases}
                    if bases & settings_class_names:
                        settings_class_names.add(node.name)
                        changed = True
    settings_class_names.discard("BaseSettings")

    for pf in parsed_files:
        getenv_names, environ_names = _file_os_aliases(pf.tree)
        for node in pf.tree.body:
            if isinstance(node, ast.ClassDef) and node.name in settings_class_names:
                env_prefix, case_sensitive = _extract_pydantic_model_config(node)
                field_map: dict[str, str] = {}
                for stmt in node.body:
                    if not isinstance(stmt, ast.AnnAssign) or not isinstance(stmt.target, ast.Name):
                        continue
                    field_name = stmt.target.id
                    if field_name.startswith("_") or field_name == "model_config":
                        continue
                    if _base_name(stmt.annotation) == "ClassVar":
                        continue
                    aliases, default_val = _extract_field_alias_and_default(
                        stmt.value, index.enums_by_name
                    )
                    raw_env = aliases[0] if aliases else f"{env_prefix}{field_name}"
                    env_name = raw_env if case_sensitive else raw_env.upper()
                    field_map[field_name] = env_name

                    acc = accumulators.setdefault(env_name, _DomainAccumulator(env_name))
                    acc.add_read(pf.rel_path, stmt.lineno, default=default_val)
                    candidates, is_known = _extract_annotation_candidates(
                        stmt.annotation, index.enums_by_name
                    )
                    if is_known:
                        for cand_val, cand_kind in candidates:
                            acc.add_evidence(cand_val, pf.rel_path, stmt.lineno, cand_kind)

                index.settings_fields[node.name] = field_map
                for mod in pf.module_names:
                    index.settings_by_mod_symbol[(mod, node.name)] = node.name

            elif isinstance(node, ast.Assign):
                direct = _extract_direct_env_read(
                    node.value, getenv_names=getenv_names, environ_names=environ_names
                )
                if direct is not None:
                    env_name, default = direct
                    for tgt in node.targets:
                        if isinstance(tgt, ast.Name):
                            for mod in pf.module_names:
                                index.var_envs_by_mod_symbol[(mod, tgt.id)] = env_name
                    acc = accumulators.setdefault(env_name, _DomainAccumulator(env_name))
                    acc.add_read(pf.rel_path, node.lineno, default=default)
                elif isinstance(node.value, ast.Call):
                    called = _base_name(node.value.func)
                    if called is not None and called in index.settings_fields:
                        for tgt in node.targets:
                            if isinstance(tgt, ast.Name):
                                for mod in pf.module_names:
                                    index.settings_var_by_mod_symbol[(mod, tgt.id)] = called

            elif isinstance(node, ast.AnnAssign) and node.value is not None:
                direct = _extract_direct_env_read(
                    node.value, getenv_names=getenv_names, environ_names=environ_names
                )
                if direct is not None and isinstance(node.target, ast.Name):
                    env_name, default = direct
                    for mod in pf.module_names:
                        index.var_envs_by_mod_symbol[(mod, node.target.id)] = env_name
                    acc = accumulators.setdefault(env_name, _DomainAccumulator(env_name))
                    acc.add_read(pf.rel_path, node.lineno, default=default)

            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                getter_env = _detect_getter_function_env(
                    node, getenv_names=getenv_names, environ_names=environ_names
                )
                if getter_env is not None:
                    for mod in pf.module_names:
                        index.getter_envs_by_mod_symbol[(mod, node.name)] = getter_env

    return index


def _detect_getter_function_env(
    fn: ast.FunctionDef | ast.AsyncFunctionDef,
    *,
    getenv_names: set[str],
    environ_names: set[str],
) -> str | None:
    local_envs: dict[str, str] = {}
    returned_envs: set[str] = set()
    for stmt in fn.body:
        if isinstance(stmt, ast.Assign):
            direct = _extract_direct_env_read(
                stmt.value, getenv_names=getenv_names, environ_names=environ_names
            )
            if direct is not None:
                for tgt in stmt.targets:
                    if isinstance(tgt, ast.Name):
                        local_envs[tgt.id] = direct[0]
        elif isinstance(stmt, ast.Return) and stmt.value is not None:
            direct = _extract_direct_env_read(
                stmt.value, getenv_names=getenv_names, environ_names=environ_names
            )
            if direct is not None:
                returned_envs.add(direct[0])
            elif isinstance(stmt.value, ast.Name) and stmt.value.id in local_envs:
                returned_envs.add(local_envs[stmt.value.id])
    if len(returned_envs) == 1:
        return next(iter(returned_envs))
    return None


@dataclass
class _Scope:
    var_to_env: dict[str, str]
    var_to_settings: dict[str, str]
    local_dicts: dict[str, tuple[str, ...]]
    getter_to_env: dict[str, str]
    module_aliases: dict[str, str]
    environ_names: set[str]
    environ_attrs: set[str]
    case_normalizers: dict[str, tuple[str, ...] | None] = field(default_factory=dict)
    local_collections: dict[str, tuple[str, ...]] = field(default_factory=dict)

    def child(self) -> _Scope:
        return _Scope(
            var_to_env=dict(self.var_to_env),
            var_to_settings=dict(self.var_to_settings),
            local_dicts=dict(self.local_dicts),
            getter_to_env=dict(self.getter_to_env),
            module_aliases=dict(self.module_aliases),
            environ_names=set(self.environ_names),
            environ_attrs=set(self.environ_attrs),
            case_normalizers=dict(self.case_normalizers),
            local_collections=dict(self.local_collections),
        )

    def bind_case_normalizer(self, name: str, mode: tuple[str, ...] | None) -> None:
        if name in self.case_normalizers and self.case_normalizers[name] != mode:
            # An assignment on a different branch may still supply the value.
            mode = None
        self.case_normalizers[name] = mode


def _normalizers_for_expr(node: ast.expr, scope: _Scope) -> tuple[str, ...] | None:
    if isinstance(node, ast.Name):
        return scope.case_normalizers.get(node.id, ())
    if isinstance(node, ast.NamedExpr):
        return _normalizers_for_expr(node.value, scope)
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr in _NORMALIZERS
        and not node.args
        and not node.keywords
    ):
        inner = _normalizers_for_expr(node.func.value, scope)
        return (*inner, node.func.attr) if inner is not None else None
    return ()


def _case_normalizer_for_expr(node: ast.expr, scope: _Scope) -> tuple[str, ...] | None:
    normalizers = _normalizers_for_expr(node, scope)
    if normalizers and any(mode in _CASE_NORMALIZERS for mode in normalizers):
        return normalizers
    return None


def _normalize_value(value: str, modes: tuple[str, ...]) -> str:
    for mode in modes:
        value = _NORMALIZERS[mode](value)
    return value


def _resolve_import_module(
    current_mods: tuple[str, ...],
    node: ast.ImportFrom,
) -> list[str]:
    if node.level == 0:
        return [node.module] if node.module else []
    candidates: list[str] = []
    for cur in current_mods:
        pkg_parts = cur.split(".")[:-1]
        up = node.level - 1
        if up <= len(pkg_parts):
            prefix = pkg_parts[: len(pkg_parts) - up]
            if node.module:
                candidates.append(".".join([*prefix, node.module]))
            elif prefix:
                candidates.append(".".join(prefix))
    return candidates


def _resolve_expr_to_env(
    node: ast.expr,
    *,
    scope: _Scope,
    index: _ProjectIndex,
    getenv_names: set[str],
    environ_names: set[str],
    rel_path: str,
    accumulators: dict[str, _DomainAccumulator],
) -> str | None:
    if isinstance(node, ast.NamedExpr):
        env_name = _resolve_expr_to_env(
            node.value,
            scope=scope,
            index=index,
            getenv_names=getenv_names,
            environ_names=environ_names,
            rel_path=rel_path,
            accumulators=accumulators,
        )
        if env_name is not None:
            scope.var_to_env[node.target.id] = env_name
            scope.bind_case_normalizer(node.target.id, _normalizers_for_expr(node.value, scope))
        return env_name

    direct = _extract_direct_env_read(
        node,
        getenv_names=getenv_names,
        environ_names=scope.environ_names,
        environ_attrs=scope.environ_attrs,
    )
    if direct is not None:
        env_name, default = direct
        acc = accumulators.setdefault(env_name, _DomainAccumulator(env_name))
        acc.add_read(rel_path, getattr(node, "lineno", 1), default=default)
        return env_name

    # Unwrap `.lower()`, `.strip()`, etc.
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr in _STRING_NORMALIZERS
        and not node.args
    ):
        return _resolve_expr_to_env(
            node.func.value,
            scope=scope,
            index=index,
            getenv_names=getenv_names,
            environ_names=environ_names,
            rel_path=rel_path,
            accumulators=accumulators,
        )

    # Unwrap `var or "default"`.
    if isinstance(node, ast.BoolOp) and isinstance(node.op, ast.Or) and node.values:
        env_name = _resolve_expr_to_env(
            node.values[0],
            scope=scope,
            index=index,
            getenv_names=getenv_names,
            environ_names=environ_names,
            rel_path=rel_path,
            accumulators=accumulators,
        )
        if env_name is not None and len(node.values) >= 2:
            fallback = _const_to_str(node.values[1])
            if fallback is not None:
                acc = accumulators.setdefault(env_name, _DomainAccumulator(env_name))
                acc.add_read(rel_path, getattr(node, "lineno", 1), default=fallback)
        return env_name

    if isinstance(node, ast.Name):
        return scope.var_to_env.get(node.id)

    if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
        base = node.value.id
        # `settings.field`
        if base in scope.var_to_settings:
            cls_name = scope.var_to_settings[base]
            return index.settings_fields.get(cls_name, {}).get(node.attr)
        # `mod_alias.CONST`
        if base in scope.module_aliases:
            mod = scope.module_aliases[base]
            return index.var_envs_by_mod_symbol.get((mod, node.attr))

    if isinstance(node, ast.Call):
        if isinstance(node.func, ast.Name) and node.func.id in scope.getter_to_env:
            return scope.getter_to_env[node.func.id]
        if isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name):
            base = node.func.value.id
            if base in scope.module_aliases:
                mod = scope.module_aliases[base]
                return index.getter_envs_by_mod_symbol.get((mod, node.func.attr))
        # `str(x)`
        if isinstance(node.func, ast.Name) and node.func.id == "str" and len(node.args) == 1:
            return _resolve_expr_to_env(
                node.args[0],
                scope=scope,
                index=index,
                getenv_names=getenv_names,
                environ_names=environ_names,
                rel_path=rel_path,
                accumulators=accumulators,
            )

    return None


def _extract_values_from_collection(
    node: ast.expr,
    enums_by_name: dict[str, _EnumInfo],
) -> list[str]:
    if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
        vals: list[str] = []
        for elt in node.elts:
            v = _expr_to_scalar_or_enum_val(elt, enums_by_name)
            if v is not None:
                vals.append(v)
        return vals
    if (
        isinstance(node, ast.Call)
        and _base_name(node.func) in {"set", "frozenset", "tuple", "list"}
        and len(node.args) == 1
    ):
        return _extract_values_from_collection(node.args[0], enums_by_name)
    return []


def _single_collection_assignments(
    tree: ast.Module,
    enums_by_name: dict[str, _EnumInfo],
) -> dict[int, dict[str, tuple[str, ...]]]:
    # Count bindings across the file, including potential rebinding in nested
    # scopes. This deliberately skips ambiguous names instead of inferring
    # control flow, imported values, or arbitrary object mutations.
    bindings: dict[str, int] = defaultdict(int)
    unsafe: set[str] = set()
    direct_statements: list[ast.stmt] = list(tree.body)
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
            bindings[node.id] += 1
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            bindings[node.name] += 1
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                direct_statements.extend(node.body)
        elif isinstance(node, ast.arg):
            bindings[node.arg] += 1
        elif isinstance(node, ast.alias):
            bindings[node.asname or node.name.split(".")[0]] += 1
        elif isinstance(node, (ast.Assign, ast.AnnAssign)) and isinstance(node.value, ast.Name):
            unsafe.add(node.value.id)
        elif isinstance(node, (ast.Global, ast.Nonlocal)):
            unsafe.update(node.names)
        elif isinstance(node, (ast.ExceptHandler, ast.MatchAs, ast.MatchStar)):
            if node.name is not None:
                bindings[node.name] += 1
        elif isinstance(node, ast.MatchMapping) and node.rest is not None:
            bindings[node.rest] += 1
        elif (isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name)) or (
            isinstance(node, ast.Subscript)
            and isinstance(node.value, ast.Name)
            and isinstance(node.ctx, (ast.Store, ast.Del))
        ):
            unsafe.add(node.value.id)

    result: dict[int, dict[str, tuple[str, ...]]] = {}
    for stmt in direct_statements:
        if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1:
            targets, value = stmt.targets, stmt.value
        elif isinstance(stmt, ast.AnnAssign) and stmt.value is not None:
            targets, value = [stmt.target], stmt.value
        else:
            continue
        if isinstance(value, ast.Call) and (
            not isinstance(value.func, ast.Name) or bindings[value.func.id] != 0 or value.keywords
        ):
            continue
        values = tuple(_extract_values_from_collection(value, enums_by_name))
        if not values:
            continue
        for target in targets:
            if (
                isinstance(target, ast.Name)
                and bindings[target.id] == 1
                and target.id not in unsafe
            ):
                result.setdefault(id(stmt), {})[target.id] = values
    return result


def _extract_match_pattern_values(
    pattern: ast.pattern,
    enums_by_name: dict[str, _EnumInfo],
) -> list[str]:
    if isinstance(pattern, ast.MatchValue):
        v = _expr_to_scalar_or_enum_val(pattern.value, enums_by_name)
        return [v] if v is not None else []
    if isinstance(pattern, ast.MatchSingleton):
        if isinstance(pattern.value, bool):
            return ["true" if pattern.value else "false"]
        return []
    if isinstance(pattern, ast.MatchOr):
        vals: list[str] = []
        for sub in pattern.patterns:
            vals.extend(_extract_match_pattern_values(sub, enums_by_name))
        return vals
    if isinstance(pattern, ast.MatchAs) and pattern.pattern is not None:
        return _extract_match_pattern_values(pattern.pattern, enums_by_name)
    return []


def _resolve_dict_keys(
    node: ast.expr,
    *,
    scope: _Scope,
    index: _ProjectIndex,
) -> tuple[str, ...] | None:
    if isinstance(node, ast.Name):
        return scope.local_dicts.get(node.id)
    if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
        base = node.value.id
        if base in scope.module_aliases:
            mod = scope.module_aliases[base]
            return index.dicts_by_mod_symbol.get((mod, node.attr))
    return _extract_dict_keys(node)


def _analyze_file(
    pf: _ParsedFile,
    index: _ProjectIndex,
    accumulators: dict[str, _DomainAccumulator],
) -> None:
    getenv_names, environ_names = _file_os_aliases(pf.tree)
    collection_assignments = _single_collection_assignments(pf.tree, index.enums_by_name)
    module_scope = _Scope(
        var_to_env={},
        var_to_settings={},
        local_dicts=dict(index.dicts_by_file.get(pf.rel_path, {})),
        getter_to_env={},
        module_aliases={},
        environ_names=set(environ_names),
        environ_attrs=set(),
    )

    # Seed module scope from imports and same-file exports.
    for mod in pf.module_names:
        for (m, sym), env_name in index.var_envs_by_mod_symbol.items():
            if m == mod:
                module_scope.var_to_env[sym] = env_name
        for (m, sym), env_name in index.getter_envs_by_mod_symbol.items():
            if m == mod:
                module_scope.getter_to_env[sym] = env_name
        for (m, sym), cls_name in index.settings_var_by_mod_symbol.items():
            if m == mod:
                module_scope.var_to_settings[sym] = cls_name

    for stmt in pf.tree.body:
        if isinstance(stmt, ast.Import):
            for alias in stmt.names:
                local = alias.asname or alias.name.split(".")[0]
                module_scope.module_aliases[local] = alias.name
        elif isinstance(stmt, ast.ImportFrom):
            mod_candidates = _resolve_import_module(pf.module_names, stmt)
            for alias in stmt.names:
                if alias.name == "*":
                    continue
                local = alias.asname or alias.name
                for mod in mod_candidates:
                    if (mod, alias.name) in index.var_envs_by_mod_symbol:
                        module_scope.var_to_env[local] = index.var_envs_by_mod_symbol[
                            (mod, alias.name)
                        ]
                    if (mod, alias.name) in index.getter_envs_by_mod_symbol:
                        module_scope.getter_to_env[local] = index.getter_envs_by_mod_symbol[
                            (mod, alias.name)
                        ]
                    if (mod, alias.name) in index.dicts_by_mod_symbol:
                        module_scope.local_dicts[local] = index.dicts_by_mod_symbol[
                            (mod, alias.name)
                        ]
                    if (mod, alias.name) in index.settings_var_by_mod_symbol:
                        module_scope.var_to_settings[local] = index.settings_var_by_mod_symbol[
                            (mod, alias.name)
                        ]

    def inspect_expr(expr: ast.expr, scope: _Scope) -> None:
        # Ensure direct env reads anywhere inside expressions are registered.
        direct = _extract_direct_env_read(
            expr,
            getenv_names=getenv_names,
            environ_names=scope.environ_names,
            environ_attrs=scope.environ_attrs,
        )
        if direct is not None:
            env_name, default = direct
            acc = accumulators.setdefault(env_name, _DomainAccumulator(env_name))
            acc.add_read(pf.rel_path, getattr(expr, "lineno", 1), default=default)

        if isinstance(expr, ast.Compare):
            operands = [expr.left, *expr.comparators]
            for left_op, op, right_op in zip(operands, expr.ops, operands[1:], strict=False):
                left_env = _resolve_expr_to_env(
                    left_op,
                    scope=scope,
                    index=index,
                    getenv_names=getenv_names,
                    environ_names=environ_names,
                    rel_path=pf.rel_path,
                    accumulators=accumulators,
                )
                right_env = _resolve_expr_to_env(
                    right_op,
                    scope=scope,
                    index=index,
                    getenv_names=getenv_names,
                    environ_names=environ_names,
                    rel_path=pf.rel_path,
                    accumulators=accumulators,
                )
                left_mode = _case_normalizer_for_expr(left_op, scope)
                right_mode = _case_normalizer_for_expr(right_op, scope)
                for compared_env, mode in ((left_env, left_mode), (right_env, right_mode)):
                    if compared_env is not None:
                        accumulators.setdefault(
                            compared_env, _DomainAccumulator(compared_env)
                        ).case_normalizers.add(mode)
                if isinstance(op, (ast.Eq, ast.NotEq)):
                    if left_env is not None:
                        val = _expr_to_scalar_or_enum_val(right_op, index.enums_by_name)
                        if val is not None:
                            accumulators.setdefault(
                                left_env, _DomainAccumulator(left_env)
                            ).add_evidence(val, pf.rel_path, expr.lineno, "comparison", left_mode)
                    if right_env is not None:
                        val = _expr_to_scalar_or_enum_val(left_op, index.enums_by_name)
                        if val is not None:
                            accumulators.setdefault(
                                right_env, _DomainAccumulator(right_env)
                            ).add_evidence(val, pf.rel_path, expr.lineno, "comparison", right_mode)
                elif isinstance(op, (ast.In, ast.NotIn)) and left_env is not None:
                    vals: Sequence[str] = (
                        scope.local_collections.get(right_op.id, ())
                        if isinstance(right_op, ast.Name)
                        else _extract_values_from_collection(right_op, index.enums_by_name)
                    )
                    for v in vals:
                        accumulators.setdefault(
                            left_env, _DomainAccumulator(left_env)
                        ).add_evidence(v, pf.rel_path, expr.lineno, "comparison", left_mode)
                    # `mode in DICT` also exposes known dict keys.
                    dict_keys = _resolve_dict_keys(right_op, scope=scope, index=index)
                    if dict_keys:
                        for k in dict_keys:
                            accumulators.setdefault(
                                left_env, _DomainAccumulator(left_env)
                            ).add_evidence(k, pf.rel_path, expr.lineno, "dict_lookup", left_mode)

        elif isinstance(expr, ast.Subscript):
            key_env = _resolve_expr_to_env(
                expr.slice,
                scope=scope,
                index=index,
                getenv_names=getenv_names,
                environ_names=environ_names,
                rel_path=pf.rel_path,
                accumulators=accumulators,
            )
            if key_env is not None:
                # Dict lookup `FEES[mode]`
                dict_keys = _resolve_dict_keys(expr.value, scope=scope, index=index)
                if dict_keys:
                    acc = accumulators.setdefault(key_env, _DomainAccumulator(key_env))
                    for k in dict_keys:
                        acc.add_evidence(k, pf.rel_path, expr.lineno, "dict_lookup")
                # Enum name lookup `Mode[mode]`
                enum_name = _base_name(expr.value)
                if enum_name is not None and enum_name in index.enums_by_name:
                    enum_info = index.enums_by_name[enum_name]
                    acc = accumulators.setdefault(key_env, _DomainAccumulator(key_env))
                    for member_name in enum_info.names:
                        acc.add_evidence(member_name, pf.rel_path, expr.lineno, "enum")

        elif isinstance(expr, ast.Call):
            # `FEES.get(mode)`
            if isinstance(expr.func, ast.Attribute) and expr.func.attr == "get" and expr.args:
                key_env = _resolve_expr_to_env(
                    expr.args[0],
                    scope=scope,
                    index=index,
                    getenv_names=getenv_names,
                    environ_names=environ_names,
                    rel_path=pf.rel_path,
                    accumulators=accumulators,
                )
                if key_env is not None:
                    dict_keys = _resolve_dict_keys(expr.func.value, scope=scope, index=index)
                    if dict_keys:
                        acc = accumulators.setdefault(key_env, _DomainAccumulator(key_env))
                        for k in dict_keys:
                            acc.add_evidence(k, pf.rel_path, expr.lineno, "dict_lookup")

            # `ColorMode(raw)`
            called_name = _base_name(expr.func)
            if called_name is not None and called_name in index.enums_by_name and expr.args:
                arg_env = _resolve_expr_to_env(
                    expr.args[0],
                    scope=scope,
                    index=index,
                    getenv_names=getenv_names,
                    environ_names=environ_names,
                    rel_path=pf.rel_path,
                    accumulators=accumulators,
                )
                if arg_env is not None:
                    enum_info = index.enums_by_name[called_name]
                    acc = accumulators.setdefault(arg_env, _DomainAccumulator(arg_env))
                    for v in enum_info.values:
                        acc.add_evidence(v, pf.rel_path, expr.lineno, "enum")

        for child in ast.iter_child_nodes(expr):
            if isinstance(child, ast.expr):
                inspect_expr(child, scope)

    def inspect_stmts(stmts: list[ast.stmt], scope: _Scope) -> None:
        for stmt in stmts:
            scope.local_collections.update(collection_assignments.get(id(stmt), {}))
            if isinstance(stmt, ast.Assign):
                inspect_expr(stmt.value, scope)
                is_env_alias = _is_environ_expr(
                    stmt.value,
                    environ_names=scope.environ_names,
                    environ_attrs=scope.environ_attrs,
                )
                env_name = _resolve_expr_to_env(
                    stmt.value,
                    scope=scope,
                    index=index,
                    getenv_names=getenv_names,
                    environ_names=environ_names,
                    rel_path=pf.rel_path,
                    accumulators=accumulators,
                )
                dict_keys = _extract_dict_keys(stmt.value)
                settings_cls = (
                    _base_name(stmt.value.func)
                    if isinstance(stmt.value, ast.Call)
                    and _base_name(stmt.value.func) in index.settings_fields
                    else None
                )
                for tgt in stmt.targets:
                    if isinstance(tgt, ast.Name):
                        if is_env_alias:
                            scope.environ_names.add(tgt.id)
                        if env_name is not None:
                            scope.var_to_env[tgt.id] = env_name
                        scope.bind_case_normalizer(
                            tgt.id,
                            _normalizers_for_expr(stmt.value, scope) if env_name else None,
                        )
                        if dict_keys is not None:
                            scope.local_dicts[tgt.id] = dict_keys
                        if settings_cls is not None:
                            scope.var_to_settings[tgt.id] = settings_cls
                    elif (
                        is_env_alias
                        and isinstance(tgt, ast.Attribute)
                        and isinstance(tgt.value, ast.Name)
                        and tgt.value.id in {"self", "cls"}
                    ):
                        scope.environ_attrs.add(tgt.attr)

            elif isinstance(stmt, ast.AnnAssign):
                if stmt.value is not None:
                    inspect_expr(stmt.value, scope)
                    is_env_alias = _is_environ_expr(
                        stmt.value,
                        environ_names=scope.environ_names,
                        environ_attrs=scope.environ_attrs,
                    )
                    if is_env_alias:
                        if isinstance(stmt.target, ast.Name):
                            scope.environ_names.add(stmt.target.id)
                            scope.environ_attrs.add(stmt.target.id)
                        elif (
                            isinstance(stmt.target, ast.Attribute)
                            and isinstance(stmt.target.value, ast.Name)
                            and stmt.target.value.id in {"self", "cls"}
                        ):
                            scope.environ_attrs.add(stmt.target.attr)
                    env_name = _resolve_expr_to_env(
                        stmt.value,
                        scope=scope,
                        index=index,
                        getenv_names=getenv_names,
                        environ_names=environ_names,
                        rel_path=pf.rel_path,
                        accumulators=accumulators,
                    )
                    if isinstance(stmt.target, ast.Name) and env_name is not None:
                        scope.var_to_env[stmt.target.id] = env_name
                        cands, is_known = _extract_annotation_candidates(
                            stmt.annotation, index.enums_by_name
                        )
                        if is_known:
                            acc = accumulators.setdefault(env_name, _DomainAccumulator(env_name))
                            for cv, ck in cands:
                                acc.add_evidence(cv, pf.rel_path, stmt.lineno, ck)
                    if isinstance(stmt.target, ast.Name):
                        scope.bind_case_normalizer(
                            stmt.target.id,
                            _normalizers_for_expr(stmt.value, scope) if env_name else None,
                        )
                    dict_keys = _extract_dict_keys(stmt.value)
                    if isinstance(stmt.target, ast.Name) and dict_keys is not None:
                        scope.local_dicts[stmt.target.id] = dict_keys

                if isinstance(stmt.target, ast.Name):
                    ann_cls = _base_name(stmt.annotation)
                    if ann_cls is not None and ann_cls in index.settings_fields:
                        scope.var_to_settings[stmt.target.id] = ann_cls

            elif isinstance(stmt, ast.Match):
                inspect_expr(stmt.subject, scope)
                case_normalizer = _case_normalizer_for_expr(stmt.subject, scope)
                subj_env = _resolve_expr_to_env(
                    stmt.subject,
                    scope=scope,
                    index=index,
                    getenv_names=getenv_names,
                    environ_names=environ_names,
                    rel_path=pf.rel_path,
                    accumulators=accumulators,
                )
                for case in stmt.cases:
                    if subj_env is not None:
                        vals = _extract_match_pattern_values(case.pattern, index.enums_by_name)
                        if vals:
                            acc = accumulators.setdefault(subj_env, _DomainAccumulator(subj_env))
                            for v in vals:
                                acc.add_evidence(
                                    v, pf.rel_path, stmt.lineno, "match", case_normalizer
                                )
                    if case.guard is not None:
                        inspect_expr(case.guard, scope)
                    inspect_stmts(case.body, scope)

            elif isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                fn_scope = scope.child()
                for arg in [
                    *stmt.args.posonlyargs,
                    *stmt.args.args,
                    *stmt.args.kwonlyargs,
                ]:
                    if arg.annotation is not None:
                        ann_cls = _base_name(arg.annotation)
                        if ann_cls is not None and ann_cls in index.settings_fields:
                            fn_scope.var_to_settings[arg.arg] = ann_cls
                inspect_stmts(stmt.body, fn_scope)

            elif isinstance(stmt, ast.ClassDef):
                cls_scope = scope.child()
                for cls_stmt in stmt.body:
                    if isinstance(cls_stmt, ast.Assign) and _is_environ_expr(
                        cls_stmt.value,
                        environ_names=cls_scope.environ_names,
                        environ_attrs=cls_scope.environ_attrs,
                    ):
                        for tgt in cls_stmt.targets:
                            if isinstance(tgt, ast.Name):
                                cls_scope.environ_attrs.add(tgt.id)
                    elif (
                        isinstance(cls_stmt, ast.AnnAssign)
                        and cls_stmt.value is not None
                        and isinstance(cls_stmt.target, ast.Name)
                        and _is_environ_expr(
                            cls_stmt.value,
                            environ_names=cls_scope.environ_names,
                            environ_attrs=cls_scope.environ_attrs,
                        )
                    ):
                        cls_scope.environ_attrs.add(cls_stmt.target.id)
                inspect_stmts(stmt.body, cls_scope)

            elif isinstance(stmt, ast.If):
                inspect_expr(stmt.test, scope)
                inspect_stmts(stmt.body, scope)
                inspect_stmts(stmt.orelse, scope)

            elif isinstance(stmt, (ast.For, ast.AsyncFor)):
                inspect_expr(stmt.iter, scope)
                inspect_stmts(stmt.body, scope)
                inspect_stmts(stmt.orelse, scope)

            elif isinstance(stmt, ast.While):
                inspect_expr(stmt.test, scope)
                inspect_stmts(stmt.body, scope)
                inspect_stmts(stmt.orelse, scope)

            elif isinstance(stmt, (ast.With, ast.AsyncWith)):
                for item in stmt.items:
                    inspect_expr(item.context_expr, scope)
                inspect_stmts(stmt.body, scope)

            elif isinstance(stmt, ast.Try):
                inspect_stmts(stmt.body, scope)
                for handler in stmt.handlers:
                    inspect_stmts(handler.body, scope)
                inspect_stmts(stmt.orelse, scope)
                inspect_stmts(stmt.finalbody, scope)

            else:
                for child in ast.iter_child_nodes(stmt):
                    if isinstance(child, ast.expr):
                        inspect_expr(child, scope)

    inspect_stmts(pf.tree.body, module_scope)


def analyze_project(
    project_root: Path,
    *,
    source_paths: Sequence[str] = (),
) -> dict[str, StaticDomain]:
    """Statically analyze Python source files in ``project_root`` for env variable domains."""
    root = project_root.resolve()
    parsed_files: list[_ParsedFile] = []

    for path in _iter_source_files(root, source_paths):
        try:
            rel = path.relative_to(root)
        except ValueError:
            continue
        rel_str = rel.as_posix()
        try:
            source = path.read_text(encoding="utf-8")
            tree = ast.parse(source, filename=rel_str)
        except (OSError, UnicodeDecodeError, SyntaxError):
            continue
        parsed_files.append(
            _ParsedFile(
                rel_path=rel_str,
                module_names=_module_names_for_rel(rel),
                tree=tree,
            )
        )

    accumulators: dict[str, _DomainAccumulator] = {}
    index = _index_project(parsed_files, accumulators)
    for pf in parsed_files:
        _analyze_file(pf, index, accumulators)

    return {name: acc.freeze() for name, acc in sorted(accumulators.items())}


def _select_tests_for_setting(
    reads: Sequence[EnvReadEvent],
    watch: WatchResult,
) -> tuple[bool, tuple[str, ...], str]:
    import_time_files = sorted({r.file for r in reads if r.import_time})
    direct_tests = sorted({r.test_nodeid for r in reads if r.test_nodeid is not None})

    if import_time_files:
        importing_test_files: set[str] = set()
        for src_file in import_time_files:
            importing_test_files.update(watch.module_importers.get(src_file, ()))

        selected = set(direct_tests)
        for nodeid in watch.collected_tests:
            test_file = nodeid.split("::", 1)[0]
            if test_file in importing_test_files:
                selected.add(nodeid)

        files_label = ", ".join(import_time_files)
        if selected:
            reason = (
                f"import-time read in {files_label}; selected {len(selected)} test(s) importing it"
            )
            return True, tuple(sorted(selected)), reason
        if watch.collected_tests:
            reason = (
                f"import-time read in {files_label}; "
                f"selected all {len(watch.collected_tests)} collected test(s)"
            )
            return True, watch.collected_tests, reason
        return True, (), f"import-time read in {files_label}; no collected tests"

    if direct_tests:
        return False, tuple(direct_tests), "direct_test_read"
    return False, (), "no_reader_tests"


def compare_watch_and_static(
    watch: WatchResult,
    static_domains: dict[str, StaticDomain],
    *,
    safe_to_try: Sequence[str] = (),
    ignore_vars: Sequence[str] = (),
) -> list[SettingReport]:
    """Merge Watch runtime observations with StaticDomain analysis into SettingReports."""
    ignored = set(ignore_vars)
    safe_set = set(safe_to_try)

    reads_by_name: dict[str, list[EnvReadEvent]] = defaultdict(list)
    for read in watch.reads:
        if read.name not in ignored:
            reads_by_name[read.name].append(read)

    setting_names = sorted(set(reads_by_name.keys()) | (safe_set - ignored))
    reports: list[SettingReport] = []

    for name in setting_names:
        reads = reads_by_name.get(name, [])
        static = static_domains.get(name)
        is_safe = name in safe_set

        raw_observed = [r.value for r in reads if r.value is not None and not r.redacted]
        static_vals = list(static.values) if static is not None else []
        sens_reason = classify_sensitivity(name, [*raw_observed, *static_vals])
        if sens_reason is None and any(r.redacted for r in reads):
            sens_reason = "redacted during observation"

        read_locations_set: set[SourceLocation] = {
            SourceLocation(file=r.file, line=r.line) for r in reads
        }
        if not read_locations_set and static is not None:
            read_locations_set.update(static.read_locations)
        read_locations = tuple(sorted(read_locations_set, key=lambda loc: (loc.file, loc.line)))

        import_time, reader_tests, selection_reason = (
            _select_tests_for_setting(reads, watch) if reads else (False, (), "not_observed")
        )

        if sens_reason is not None:
            observed_redacted = (REDACTED,) if any(r.value is not None for r in reads) else ()
            reports.append(
                SettingReport(
                    name=name,
                    sensitive=True,
                    sensitivity_reason=sens_reason,
                    safe_to_try=False,
                    import_time=import_time,
                    read_locations=read_locations,
                    reader_tests=reader_tests,
                    selection_reason=selection_reason if reads else None,
                    observed_values=observed_redacted,
                    domain_known=False,
                    candidate_values=(),
                    untried_values=(),
                    trials=(),
                    skipped_reason=f"blocked: {sens_reason}",
                )
            )
            continue

        if not reads:
            reports.append(
                SettingReport(
                    name=name,
                    sensitive=False,
                    sensitivity_reason=None,
                    safe_to_try=is_safe,
                    import_time=False,
                    read_locations=read_locations,
                    reader_tests=(),
                    selection_reason=None,
                    observed_values=(),
                    domain_known=static.domain_known if static is not None else False,
                    candidate_values=static.values if static is not None else (),
                    untried_values=static.values if static is not None else (),
                    trials=(),
                    skipped_reason="not read during watched test run",
                )
            )
            continue

        observed_values = tuple(sorted(set(raw_observed)))
        observed_set = set(observed_values)

        if static is not None and static.domain_known:
            domain_known = True
            candidate_values = static.values
            if static.case_normalizers:
                observed_keys = {
                    tuple(_normalize_value(v, modes) for modes in static.case_normalizers)
                    for v in observed_set
                }
                untried_values = tuple(
                    v
                    for v in candidate_values
                    if tuple(_normalize_value(v, modes) for modes in static.case_normalizers)
                    not in observed_keys
                )
            else:
                untried_values = tuple(v for v in candidate_values if v not in observed_set)
        else:
            domain_known = False
            candidate_values = ()
            untried_values = ()

        skipped_reason: str | None = None
        if not domain_known:
            skipped_reason = "unknown domain"
        elif not untried_values:
            skipped_reason = "all known values already tried"
        elif not is_safe:
            skipped_reason = "not listed in safe_to_try"
        elif not reader_tests:
            skipped_reason = "no tests associated with setting"

        reports.append(
            SettingReport(
                name=name,
                sensitive=False,
                sensitivity_reason=None,
                safe_to_try=is_safe,
                import_time=import_time,
                read_locations=read_locations,
                reader_tests=reader_tests,
                selection_reason=selection_reason,
                observed_values=observed_values,
                domain_known=domain_known,
                candidate_values=candidate_values,
                untried_values=untried_values,
                trials=(),
                skipped_reason=skipped_reason,
            )
        )

    return reports
