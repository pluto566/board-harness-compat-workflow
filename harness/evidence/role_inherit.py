"""Safe cross-revision incremental inheritance for `roles_*.csv` pin role tables.

Only pins that match the strict tuple (connector, cavity, named net, non-empty device-pin
set, series components) against a previously `CONFIRMED` row are copied into the new draft
as `CONFIRMED`. Anonymous EDA nets, moved cavities, renamed nets, changed device pins or
series components, pins without device-pin evidence and previously unconfirmed rows always
stay pending for explicit human review.
"""

from __future__ import annotations

import csv
import io
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..adapters.parsers import EXTRA_ROLE_FIELDS, infer_electrical_attr, is_anonymous_eda_net
from ..io_utils import require

_BASE_COLUMNS = (
    "connector_ref", "cavity", "net_name", "device_pins", "series_components",
    "protocol", "role", "voltage_nom_mv", "max_tolerant_mv", "current_ma", "signal", "notes", "confirm_status",
)
_OPTIONAL_COLUMNS = (*EXTRA_ROLE_FIELDS, "expected_net", "expected_device_pin", "source")
ROLE_CSV_COLUMNS = (*_BASE_COLUMNS, *_OPTIONAL_COLUMNS)
_REQUIRED_PREV_COLUMNS: tuple[str, ...] = (
    "connector_ref", "cavity", "net_name", "device_pins", "confirm_status",
    "protocol", "role", "voltage_nom_mv", "max_tolerant_mv", "current_ma",
)
_INHERITED_FIELDS: tuple[str, ...] = (
    "protocol", "role", "signal", "voltage_nom_mv", "max_tolerant_mv", "current_ma",
    *_OPTIONAL_COLUMNS,
)
_INHERITED_MARK = "inherited_from="
_MIGRATED_NOTE = "网络自旧版孔位迁移，请人工核对"
_PIN_SPLIT_RE = re.compile(r"[;,\s]+")
_NOTE_JOINER = "；"


@dataclass(frozen=True)
class RoleInheritanceResult:
    """Outcome of one inheritance pass; rows are copies, never the caller's objects."""

    rows: list[dict[str, Any]]
    inherited_count: int
    changed_count: int
    todo_rows: int
    suggested_rows: int
    prev_board_label: str
    prev_roles_csv: str

    def summary(self) -> dict[str, Any]:
        return {
            "prev_roles_csv": self.prev_roles_csv,
            "prev_board_label": self.prev_board_label,
            "inherited_count": self.inherited_count,
            "changed_count": self.changed_count,
            "todo_rows": self.todo_rows,
            "suggested_rows": self.suggested_rows,
            "pending_count": self.todo_rows + self.suggested_rows,
        }


def _clean_row(raw: Mapping[str, Any]) -> dict[str, str]:
    return {
        str(key).strip(): ("" if value is None else str(value).strip())
        for key, value in raw.items() if key is not None and str(key).strip()
    }


def _status(row: Mapping[str, Any]) -> str:
    return str(row.get("confirm_status") or "").strip().upper()


def _normalize_device_pins(raw: Any) -> tuple[str, ...]:
    text = str(raw or "").strip()
    return tuple(sorted(part for part in _PIN_SPLIT_RE.split(text) if part))


def _has_todo_value(row: Mapping[str, Any]) -> bool:
    return any(str(value).strip().upper() == "TODO" for value in row.values())


def _load_previous_confirmed(path: Path) -> list[dict[str, str]]:
    if not path.is_file():
        raise FileNotFoundError(f"上一版角色表 CSV 不存在: {path}")
    try:
        text = path.read_bytes().decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ValueError(f"上一版角色表需要 UTF-8/UTF-8-SIG 编码: {path}: {exc}") from exc
    reader = csv.DictReader(io.StringIO(text, newline=""))
    fieldnames = {str(name).strip() for name in (reader.fieldnames or []) if name}
    require(len(fieldnames) == len(reader.fieldnames or ()), "ROLE_TABLE_SCHEMA", str(path), "上一版角色表含重复列")
    missing = [col for col in _REQUIRED_PREV_COLUMNS if col not in fieldnames]
    if missing:
        raise ValueError(f"上一版角色表缺少必需列 {missing}: {path}")

    previous: list[dict[str, str]] = []
    for raw in reader:
        row = _clean_row(raw)
        if not row.get("connector_ref") or not row.get("cavity"):
            continue
        if _status(row) != "CONFIRMED" or _has_todo_value(row):
            continue
        if not row.get("protocol") or not row.get("role"):
            continue
        row["signal"] = row.get("signal") or row.get("signal_name", "")
        row["expected_net"] = row.get("expected_net") or row.get("net", "")
        previous.append(row)
    return previous


def _append_note(notes: Any, addition: str) -> str:
    current = str(notes or "").strip()
    if addition in current:
        return current
    return f"{current}{_NOTE_JOINER}{addition}" if current else addition


def _connector_map(conn_ref_map: Mapping[str, str] | None) -> dict[str, str]:
    if conn_ref_map is None:
        return {}
    if not isinstance(conn_ref_map, Mapping):
        raise ValueError("conn_ref_map 必须为 {new_conn: old_conn} 映射")
    return {str(key).strip(): str(value).strip() for key, value in conn_ref_map.items()}


def apply_role_inheritance(
    rows: Iterable[Mapping[str, Any]],
    *,
    prev_roles_csv: Path | str,
    prev_board_label: str = "",
    conn_ref_map: Mapping[str, str] | None = None,
) -> RoleInheritanceResult:
    """Copy strictly matching previous `CONFIRMED` pins into a new draft; never auto-approve deltas.

    `changed_count` counts rows that still have a confirmed record at the same mapped pin but
    whose net name, device-pin set or series components changed, plus named nets that only
    exist at another old cavity (a moved pin). Rows that are merely anonymous / previously
    unconfirmed / brand-new are left pending without being counted as changed.
    """
    prev_path = Path(str(prev_roles_csv)).expanduser()
    previous = _load_previous_confirmed(prev_path)
    label = str(prev_board_label).strip() or prev_path.stem
    ref_map = _connector_map(conn_ref_map)

    previous_by_pin: dict[tuple[str, str], dict[str, str]] = {}
    net_to_cavities: dict[tuple[str, str], set[str]] = {}
    for old_row in previous:
        old_conn = old_row["connector_ref"]
        old_cavity = old_row["cavity"]
        require((old_conn, old_cavity) not in previous_by_pin, "DUPLICATE_ENDPOINT", str(prev_path),
                f"上一版角色表重复引脚 {old_conn}.{old_cavity}")
        previous_by_pin[(old_conn, old_cavity)] = old_row
        old_net = old_row.get("net_name", "")
        if old_net:
            net_to_cavities.setdefault((old_conn, old_net), set()).add(old_cavity)

    out_rows: list[dict[str, Any]] = []
    inherited_count = 0
    changed_count = 0
    for raw in rows:
        row = dict(raw)
        status = _status(row)
        if status == "CONFIRMED":
            out_rows.append(row)
            continue

        connector = str(row.get("connector_ref") or "").strip()
        cavity = str(row.get("cavity") or "").strip()
        old_conn = ref_map.get(connector, connector)
        net_name = str(row.get("net_name") or "").strip()
        device_pins = _normalize_device_pins(row.get("device_pins"))
        series_components = _normalize_device_pins(row.get("series_components"))
        candidate = previous_by_pin.get((old_conn, cavity))
        if status == "AUTO_SAFE":
            if candidate is None or not any(candidate.get(col) for col in _OPTIONAL_COLUMNS):
                out_rows.append(row)
                continue
            row["confirm_status"] = "TODO"
        counted_change = False

        if candidate is not None:
            old_net = candidate.get("net_name", "")
            old_pins = _normalize_device_pins(candidate.get("device_pins"))
            old_series = _normalize_device_pins(candidate.get("series_components"))
            strict_match = bool(
                net_name
                and net_name == old_net
                and not is_anonymous_eda_net(net_name)
                and device_pins
                and device_pins == old_pins
                and series_components == old_series
            )
            if strict_match:
                for column in _INHERITED_FIELDS:
                    row[column] = candidate.get(column, "")
                require(infer_electrical_attr(net_name, override=candidate) == infer_electrical_attr(net_name, override=row),
                        "ROLE_INHERITANCE", str(prev_path), f"{old_conn}.{cavity} 继承后电气属性不一致，请人工核对")
                row["confirm_status"] = "CONFIRMED"
                row["notes"] = _append_note(row.get("notes"), f"{_INHERITED_MARK}{label}:{old_conn}.{cavity}")
                inherited_count += 1
                out_rows.append(row)
                continue
            if old_net != net_name or old_pins != device_pins or old_series != series_components:
                changed_count += 1
                counted_change = True

        same_pin_had_net = candidate is not None and candidate.get("net_name", "") == net_name
        moved_from = net_to_cavities.get((old_conn, net_name), set()) - {cavity}
        if net_name and not is_anonymous_eda_net(net_name) and moved_from and not same_pin_had_net:
            row["notes"] = _append_note(row.get("notes"), _MIGRATED_NOTE)
            if not counted_change:
                changed_count += 1

        if not status:
            row["confirm_status"] = "TODO"
        out_rows.append(row)

    todo_rows = sum(1 for row in out_rows if _status(row) == "TODO")
    suggested_rows = sum(1 for row in out_rows if _status(row) == "SUGGESTED_CONFIRM")
    return RoleInheritanceResult(
        rows=out_rows,
        inherited_count=inherited_count,
        changed_count=changed_count,
        todo_rows=todo_rows,
        suggested_rows=suggested_rows,
        prev_board_label=label,
        prev_roles_csv=str(prev_path),
    )


def roles_csv_text(rows: Iterable[Mapping[str, Any]]) -> str:
    """Serialize role rows back to the canonical `roles_<board_id>.csv` layout."""
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, lineterminator="\n")
    records = list(rows)
    extras = [key for key in _OPTIONAL_COLUMNS if any(row.get(key) not in ("", None) for row in records)]
    columns = (*_BASE_COLUMNS, *extras)
    writer.writerow(columns)
    for row in records:
        writer.writerow(["" if row.get(column) is None else str(row.get(column)) for column in columns])
    return buffer.getvalue()


__all__ = ["ROLE_CSV_COLUMNS", "RoleInheritanceResult", "apply_role_inheritance", "roles_csv_text"]
