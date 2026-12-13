"""Self-contained offline HTML5 renderer for interactive per-pin role confirmation (`roles_editor.html`)."""

from __future__ import annotations

import csv
import html
import io
import json
import re
from collections.abc import Mapping
from functools import lru_cache
from importlib import resources
from pathlib import Path
from typing import Any

from ..adapters.parsers import EXTRA_ROLE_FIELDS
from ..evidence.role_confirm import PROTOCOL_VALID_ROLES, VALID_PROTOCOLS
from ..io_utils import strict_json_object

SCHEMA_ROLES_EDITOR_PAYLOAD_V1 = "roles-editor-payload/1"


@lru_cache(maxsize=8)
def _load_template(filename: str) -> str:
    return resources.files("harness.reporting.templates").joinpath(filename).read_text(encoding="utf-8")


def _safe_embedded_json(data: dict[str, Any]) -> str:
    raw = json.dumps(data, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    return raw.replace("</", "<\\/").replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")


def _load_payload_from_workspace(workspace_path: Path) -> dict[str, Any]:
    ws_file = (workspace_path / "workspace.json") if workspace_path.is_dir() else workspace_path
    ws_doc = strict_json_object(ws_file.read_bytes(), str(ws_file))
    ws_dir = ws_file.parent
    harnesses = ws_doc.get("harnesses") or []
    harness_id = Path(str(harnesses[0])).stem.replace("harness_", "") if harnesses else "H01"

    boards_out: list[dict[str, Any]] = []
    for b in ws_doc.get("boards", []):
        if not isinstance(b, Mapping):
            continue
        bid = str(b.get("board_id") or "")
        if not bid:
            continue
        rel_csv = str(b.get("role_table") or b.get("role_table_draft") or f"roles_{bid}.csv")
        csv_path = ws_dir / rel_csv
        rows: list[dict[str, Any]] = []
        if csv_path.is_file():
            text = csv_path.read_bytes().decode("utf-8-sig")
            for row in csv.DictReader(io.StringIO(text, newline="")):
                rows.append({(k or "").strip(): (v or "").strip() for k, v in row.items() if k})
        boards_out.append(
            {
                "board_id": bid,
                "role": str(b.get("role") or "board"),
                "role_table_draft": rel_csv,
                "rows": rows,
            }
        )
    return {
        "schema": SCHEMA_ROLES_EDITOR_PAYLOAD_V1,
        "workspace_id": str(ws_doc.get("workspace_id") or ws_dir.name or "workspace"),
        "harness_id": harness_id,
        "assist_llm_note": "",
        "boards": boards_out,
    }


def _normalize_payload(source: Mapping[str, Any] | Path | str) -> dict[str, Any]:
    if isinstance(source, (Path, str)):
        raw = _load_payload_from_workspace(Path(source))
    else:
        raw = dict(source)
    return {
        "schema": SCHEMA_ROLES_EDITOR_PAYLOAD_V1,
        "workspace_id": str(raw.get("workspace_id") or "workspace"),
        "harness_id": str(raw.get("harness_id") or "H01"),
        "assist_llm_note": str(raw.get("assist_llm_note") or ""),
        "valid_protocols": sorted(VALID_PROTOCOLS),
        "extra_role_fields": EXTRA_ROLE_FIELDS,
        "protocol_valid_roles": {k: sorted(v) for k, v in sorted(PROTOCOL_VALID_ROLES.items())},
        "boards": list(raw.get("boards") or []),
    }


def render_roles_editor_html(source: Mapping[str, Any] | Path | str) -> str:
    """Render self-contained offline HTML5 `roles_editor.html` with zero external URLs."""
    payload = _normalize_payload(source)
    esc = html.escape
    llm_note = payload["assist_llm_note"].strip()
    llm_banner = (
        f'<div class="notice-banner" id="assist-llm-banner">{esc(llm_note)}</div>'
        if llm_note
        else ""
    )
    replacements = {
        "__WORKSPACE_ID__": esc(payload["workspace_id"]),
        "__HARNESS_ID__": esc(payload["harness_id"]),
        "__ASSIST_LLM_BANNER__": llm_banner,
        "/*__ROLES_EDITOR_CSS__*/": _load_template("roles_editor.css").strip(),
        "__JSON_BLOB__": _safe_embedded_json(payload),
        "/*__ROLES_EDITOR_JS__*/": _load_template("roles_editor.js").strip(),
    }
    pattern = re.compile("|".join(re.escape(k) for k in replacements))
    return pattern.sub(lambda m: replacements[m.group(0)], _load_template("roles_editor.html"))


__all__ = ["SCHEMA_ROLES_EDITOR_PAYLOAD_V1", "render_roles_editor_html"]
