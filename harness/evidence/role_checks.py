"""Electrical attribute and role status checks shared by role confirmation paths."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from ..adapters.parsers import EXTRA_ROLE_FIELDS
from ..io_utils import ConfirmationRequiredV2, is_exact_int

_REQUIRED_NON_TODO_COLS = ("protocol", "role", "voltage_nom_mv", "max_tolerant_mv", "current_ma", *EXTRA_ROLE_FIELDS)


def check_voltage_tolerance(v_nom: int | None, v_tol: int | None, *, loc: str) -> None:
    """Same-sign rails compare magnitudes; a non-zero opposite-sign tolerance is invalid.

    A zero tolerance acts as an "unspecified" sentinel only for non-positive rails.
    """
    if v_nom is None or v_tol is None or (v_nom <= 0 and v_tol == 0):
        return
    if (v_nom < 0) != (v_tol < 0):
        raise ConfirmationRequiredV2("INVALID_ATTRIBUTE", loc, f"max_tolerant_mv ({v_tol}) 与 voltage_nom_mv ({v_nom}) 符号相反")
    if (v_tol < v_nom) if v_nom >= 0 else (v_tol > v_nom):
        raise ConfirmationRequiredV2("INVALID_ATTRIBUTE", loc, f"max_tolerant_mv ({v_tol}) 绝对值不能小于 voltage_nom_mv ({v_nom})")


def _parse_opt_int(val: Any, *, field: str, loc: str, allow_negative: bool = False) -> int | None:
    if val is None or val == "":
        return None
    if isinstance(val, str):
        text = val.strip()
        if not text:
            return None
        if text.upper() == "TODO":
            raise ConfirmationRequiredV2("INVALID_ATTRIBUTE", loc, f"{field} 不能为 TODO 占位符")
        try:
            parsed = int(text)
        except ValueError as exc:
            raise ConfirmationRequiredV2("INVALID_ATTRIBUTE", loc, f"{field} 必须为整数，收到 {val!r}") from exc
    elif is_exact_int(val):
        parsed = val
    else:
        raise ConfirmationRequiredV2("INVALID_ATTRIBUTE", loc, f"{field} 必须为整数，收到 {val!r}")
    if parsed < 0 and not allow_negative:
        raise ConfirmationRequiredV2("INVALID_ATTRIBUTE", loc, f"{field} 不能为负数: {parsed}")
    return parsed


def _parse_extended_attributes(raw: Mapping[str, Any], loc: str) -> dict[str, str]:
    values = {}
    for key in EXTRA_ROLE_FIELDS:
        value = raw.get(key)
        if value in ("", None):
            continue
        if key in ("voltage_min_mv", "voltage_max_mv"):
            value = _parse_opt_int(value, field=key, loc=loc, allow_negative=True)
            if value is not None:
                values[key] = str(value)
        elif key == "active_low" and str(value).lower() in ("true", "false"):
            values[key] = str(value).lower()
        elif key == "active_low" or not isinstance(value, str) or value.strip().upper() in ("", "TODO"):
            raise ConfirmationRequiredV2("INVALID_ATTRIBUTE", loc, f"{key} 不是有效电气属性")
        else:
            values[key] = value.strip()
    return values


def _row_pending_cols(row: Mapping[str, str]) -> list[str]:
    return [c for c in _REQUIRED_NON_TODO_COLS if str(row.get(c) or "").strip().upper() == "TODO"]


def _is_row_pending(row: Mapping[str, str]) -> bool:
    status = str(row.get("confirm_status") or "").strip().upper()
    if "confirm_status" in row and status not in ("CONFIRMED", "AUTO_SAFE"):
        return True
    return bool(_row_pending_cols(row)) or not str(row.get("role") or "").strip()
