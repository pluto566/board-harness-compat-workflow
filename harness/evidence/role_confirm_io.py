"""Input loader and schema envelope validator for `role-confirmations/1` JSON files."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from ..io_utils import ConfirmationRequiredV2

SCHEMA_ROLE_CONFIRMATIONS_V1 = "role-confirmations/1"
_BENIGN_ENVELOPE_KEYS: frozenset[str] = frozenset({"schema", "workspace_id", "exported_at", "generated_by"})


def load_confirmations_file(
    path_or_text: Path | str,
    *,
    source: str | None = None,
) -> tuple[list[Any], dict[str, Any]]:
    """Load `role-confirmations/1`, legacy `{confirmations: [...]}`, or `[...]` JSON.

    Strips only benign envelope metadata (`schema`, `workspace_id`, `exported_at`, `generated_by`)
    while preserving any unexpected or forbidden keys in `extra_args` so `AUTO_CONFIRM_FORBIDDEN`
    and schema guards remain active.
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

    try:
        parsed = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"{src_label} 不是合法 JSON: {exc}") from exc

    if isinstance(parsed, list):
        return parsed, {}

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
        items = parsed.get("confirmations")
        if items is None:
            return [], extra
        if isinstance(items, list):
            return items, extra
        return [items], extra

    raise ValueError(f"{src_label} 必须为 JSON 数组或含 confirmations 字段的对象")


__all__ = ["SCHEMA_ROLE_CONFIRMATIONS_V1", "load_confirmations_file"]
