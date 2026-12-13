"""Input loader and schema envelope validator for `role-confirmations/1` JSON files."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from ..io_utils import ConfirmationRequiredV2, strict_json_loads

SCHEMA_ROLE_CONFIRMATIONS_V1 = "role-confirmations/1"
_BENIGN_ENVELOPE_KEYS: frozenset[str] = frozenset({"schema", "exported_at", "generated_by"})
FORBIDDEN_AUTO_KEYS = frozenset({
    "auto_confirm", "confirm_all", "approve_all", "accept_all", "accept_suggested", "all", "auto", "force_all",
})


def validate_confirmation_binding(extra: Mapping[str, Any], expected: object) -> None:
    """Preflight before overwriting a scaffold, and again against the manifest at binding."""
    for key in FORBIDDEN_AUTO_KEYS:
        if key in extra:
            raise ConfirmationRequiredV2("AUTO_CONFIRM_FORBIDDEN", key, f"严禁自动/全量确认参数 {key!r}，请逐引脚显式确认")
    if "workspace_id" in extra and (not isinstance(expected, str) or not expected or expected != extra["workspace_id"]):
        raise ConfirmationRequiredV2(
            "STALE_ROLE_CONFIRMATIONS", "workspace_id",
            "确认文件须绑定当前工作区版本。请指定工作区，从当前 roles_editor.html 重新核对并导出清单。",
        )


def load_confirmations_file(
    path_or_text: Path | str,
    *,
    source: str | None = None,
) -> tuple[list[Any], dict[str, Any]]:
    """Load `role-confirmations/1`, legacy `{confirmations: [...]}`, or `[...]` JSON.

    Retain the declared workspace identity and forbidden fields for the shared write guard.
    Only bare, inline per-pin entries are direct manual confirmations.
    """
    if isinstance(path_or_text, str) and path_or_text.lstrip()[:1] in ("{", "["):
        raw_text = path_or_text
        src_label = source or "<confirmations_json>"
    else:
        path = Path(str(path_or_text)).expanduser()
        if not path.is_file():
            raise FileNotFoundError(f"未找到确认清单文件: {path}")
        raw_text = path.read_text(encoding="utf-8-sig")
        src_label = source or str(path)

    parsed = strict_json_loads(raw_text, src_label)

    if isinstance(parsed, list):
        return parsed, {} if isinstance(path_or_text, str) and path_or_text.lstrip().startswith("[") else {"workspace_id": None}

    if isinstance(parsed, dict):
        if "schema" in parsed and parsed["schema"] is not None:
            if parsed["schema"] != SCHEMA_ROLE_CONFIRMATIONS_V1:
                raise ConfirmationRequiredV2(
                    "CONFIRMATIONS_SCHEMA",
                    src_label,
                    f"确认清单 schema 无效: {parsed['schema']!r}，期望 {SCHEMA_ROLE_CONFIRMATIONS_V1!r}",
                )
        extra = {
            k: v
            for k, v in parsed.items()
            if k != "confirmations" and k not in _BENIGN_ENVELOPE_KEYS
        }
        extra.setdefault("workspace_id", None)
        items = parsed.get("confirmations")
        if items is None:
            return [], extra
        if isinstance(items, list):
            return items, extra
        return [items], extra

    raise ValueError(f"{src_label} 必须为 JSON 数组或含 confirmations 字段的对象")


__all__ = ["SCHEMA_ROLE_CONFIRMATIONS_V1", "load_confirmations_file", "validate_confirmation_binding"]
