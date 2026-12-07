"""Automated architecture boundary and file-size guard tests for `harness/`."""

from __future__ import annotations

import ast
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HARNESS_DIR = ROOT / "harness"
LEGACY_DIR = HARNESS_DIR / "legacy"
RECHECK_DIR = HARNESS_DIR / "recheck"
SOLVER_DIR = HARNESS_DIR / "solver"
BENCHMARKS_DIR = ROOT / "cases" / "benchmarks"
MAX_MODULE_LINES = 450


def _iter_py_files(directory: Path, *, exclude_dir: Path | None = None) -> list[Path]:
    files: list[Path] = []
    for path in sorted(directory.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        if exclude_dir is not None and path.is_relative_to(exclude_dir):
            continue
        files.append(path)
    return files


def _module_parts_for_file(py_file: Path) -> list[str]:
    rel = py_file.relative_to(ROOT).with_suffix("")
    parts = list(rel.parts)
    if parts and parts[-1] == "__init__":
        parts = parts[:-1]
    return parts


def _resolve_imports(py_file: Path) -> list[tuple[int, str]]:
    """Return `(lineno, fully_qualified_target)` for every import statement in `py_file`."""
    tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
    pkg_parts = _module_parts_for_file(py_file)
    if py_file.name != "__init__.py" and pkg_parts:
        pkg_parts = pkg_parts[:-1]

    targets: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                targets.append((node.lineno, alias.name))
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0:
                base = node.module or ""
                if base:
                    targets.append((node.lineno, base))
                for alias in node.names:
                    if alias.name != "*" and base:
                        targets.append((node.lineno, f"{base}.{alias.name}"))
            else:
                up = node.level - 1
                anchor = pkg_parts[: len(pkg_parts) - up] if up <= len(pkg_parts) else []
                rel_mod = node.module.split(".") if node.module else []
                full = anchor + rel_mod
                if full:
                    targets.append((node.lineno, ".".join(full)))
                for alias in node.names:
                    if alias.name != "*":
                        targets.append((node.lineno, ".".join(full + [alias.name])))
    return targets


def _matches_prefix(target: str, prefix: str) -> bool:
    return target == prefix or target.startswith(prefix + ".")


class ArchitectureGuardTests(unittest.TestCase):
    def test_recheck_and_solver_bidirectional_isolation(self) -> None:
        violations: list[str] = []
        for py_file in _iter_py_files(RECHECK_DIR):
            for lineno, target in _resolve_imports(py_file):
                if _matches_prefix(target, "harness.solver"):
                    rel = py_file.relative_to(ROOT).as_posix()
                    violations.append(f"{rel}:{lineno} imports {target}")

        for py_file in _iter_py_files(SOLVER_DIR):
            for lineno, target in _resolve_imports(py_file):
                if _matches_prefix(target, "harness.recheck"):
                    rel = py_file.relative_to(ROOT).as_posix()
                    violations.append(f"{rel}:{lineno} imports {target}")

        self.assertEqual(violations, [], "Violated solver <-> recheck isolation:\n" + "\n".join(violations))

    def test_pure_stdlib_zero_third_party_dependencies(self) -> None:
        stdlib = sys.stdlib_module_names
        active_allowed = stdlib | {"harness", "cases"}
        legacy_allowed = stdlib | {"harness", "tests", "tools"}
        violations: list[str] = []

        for py_file in _iter_py_files(HARNESS_DIR):
            allowed = legacy_allowed if py_file.is_relative_to(LEGACY_DIR) else active_allowed
            tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
            rel = py_file.relative_to(ROOT).as_posix()
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        top = alias.name.split(".")[0]
                        if top not in allowed:
                            violations.append(f"{rel}:{node.lineno} imports non-stdlib '{alias.name}'")
                elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                    top = node.module.split(".")[0]
                    if top not in allowed:
                        violations.append(f"{rel}:{node.lineno} imports non-stdlib '{node.module}'")

        for py_file in _iter_py_files(BENCHMARKS_DIR):
            tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
            rel = py_file.relative_to(ROOT).as_posix()
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        top = alias.name.split(".")[0]
                        if top not in active_allowed:
                            violations.append(f"{rel}:{node.lineno} imports non-stdlib '{alias.name}'")
                elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                    top = node.module.split(".")[0]
                    if top not in active_allowed:
                        violations.append(f"{rel}:{node.lineno} imports non-stdlib '{node.module}'")

        self.assertEqual(violations, [], "Non-stdlib imports detected:\n" + "\n".join(violations))

    def test_single_file_line_count_cap(self) -> None:
        oversized: list[str] = []
        checked = _iter_py_files(HARNESS_DIR, exclude_dir=LEGACY_DIR) + _iter_py_files(BENCHMARKS_DIR)
        self.assertGreater(len(checked), 0)
        for py_file in checked:
            lines = len(py_file.read_text(encoding="utf-8").splitlines())
            if lines > MAX_MODULE_LINES:
                rel = py_file.relative_to(ROOT).as_posix()
                oversized.append(f"{rel}: {lines} lines (limit {MAX_MODULE_LINES})")

        self.assertEqual(oversized, [], "Modules exceed single-file line cap:\n" + "\n".join(oversized))

    def test_no_dual_version_remnants(self) -> None:
        self.assertFalse((ROOT / "harness_v2").exists(), "Legacy duplicate package `harness_v2/` still exists")
        self.assertFalse((ROOT / "cases" / "v2").exists(), "Legacy duplicate directory `cases/v2/` still exists")
        stale: list[str] = []
        for py_file in _iter_py_files(HARNESS_DIR) + _iter_py_files(BENCHMARKS_DIR):
            text = py_file.read_text(encoding="utf-8")
            if "harness_v2" in text:
                stale.append(py_file.relative_to(ROOT).as_posix())
        self.assertEqual(stale, [], "Stale `harness_v2` references remain in:\n" + "\n".join(stale))

    def test_builtin_catalog_keys_globally_unique(self) -> None:
        from harness.catalog.builtins import build_builtin_specs

        specs = build_builtin_specs()
        self.assertGreater(len(specs), 0)
        by_part: dict[str, list[str]] = {}
        key_owners: dict[str, set[str]] = {}
        for spec in specs:
            norm_pn = spec.part_number.strip().upper()
            by_part.setdefault(norm_pn, []).append(spec.part_number)
            keys = [norm_pn]
            if spec.lcsc_part and spec.lcsc_part.strip():
                keys.append(spec.lcsc_part.strip().upper())
            for alias in spec.footprint_aliases:
                if alias.strip():
                    keys.append(alias.strip().upper())
            for k in keys:
                key_owners.setdefault(k, set()).add(norm_pn)

        dup_parts = {k: v for k, v in by_part.items() if len(v) > 1}
        self.assertEqual(dup_parts, {}, f"Duplicate builtin part_number entries: {dup_parts}")
        conflicts = {k: sorted(v) for k, v in key_owners.items() if len(v) > 1}
        self.assertEqual(conflicts, {}, f"Builtin catalog key/alias conflicts across parts: {conflicts}")


if __name__ == "__main__":
    unittest.main()
