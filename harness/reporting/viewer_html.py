"""Self-contained single-file HTML5 wiring comparison viewer renderer."""

from __future__ import annotations

import html
import json
import re
from collections.abc import Sequence
from functools import lru_cache
from importlib import resources
from typing import Any

from ..contracts import (
    MatrixCellV2,
    RecheckProofV2,
    SolveResultV2,
    WorkOrderV2,
    WorkspaceEvidenceV2,
)
from .sop_continuity import continuity_badge_class
from .viewer_payload import SIGNAL_PALETTE, build_viewer_payload
from .wiring_svg import render_wiring_svg

@lru_cache(maxsize=8)
def _load_template(filename: str) -> str:
    return resources.files("harness.reporting.templates").joinpath(filename).read_text(encoding="utf-8")


def _safe_embedded_json(data: dict[str, Any]) -> str:
    raw = json.dumps(data, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    return raw.replace("</", "<\\/").replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")


def render_wiring_viewer_html(
    workspace: WorkspaceEvidenceV2,
    order: WorkOrderV2,
    solve_result: SolveResultV2,
    recheck_proof: RecheckProofV2 | None = None,
    matrix_cells: Sequence[MatrixCellV2] = (),
) -> str:
    """Generate single-file self-contained interactive HTML/SVG wiring comparison viewer."""
    payload = build_viewer_payload(workspace, order, solve_result, recheck_proof, matrix_cells)
    initial_svg = render_wiring_svg(payload)
    esc = html.escape

    verdict = payload["verdict"]
    v_cls = {"PASS": "b-pass", "REPIN": "b-repin", "UNSAT": "b-unsat"}.get(verdict, "b-warn")
    cont_status = payload["workspace"]["continuity_status"]
    cont_cls = continuity_badge_class(cont_status, viewer=True)
    ev_tier = payload["workspace"]["evidence_tier"]
    ev_cls = "b-pass" if ev_tier == "eda_verified" else ("b-synth" if ev_tier == "synthetic_benchmark" else "b-warn")

    rc = payload["recheck"]
    if rc is None:
        rc_label, rc_cls = "recheck: NOT_RUN", "b-warn"
    elif rc["passed"]:
        rc_label, rc_cls = f"recheck: VERIFIED (nets={rc['merged_net_count']}, S0={rc['s0_findings_count']})", "b-pass"
    else:
        rc_label, rc_cls = f"recheck: FAILED (S0={rc['s0_findings_count']})", "b-unsat"

    board_opts = "".join(
        f'<option value="{esc(tb["board_id"])}"{" selected" if tb["board_id"] == payload["default_target_board"] else ""}>'
        f'{esc(tb["board_id"])}.{esc(tb["connector_ref"])} '
        f'[{"必选" if tb["required"] else "历史/对照"}]</option>'
        for tb in payload["target_boards"]
    )
    sol_opts = "".join(
        f'<option value="{idx}">Rank #{s["rank"]} · {esc(s["harness_id"])} '
        f'({esc(s["verdict"])}, moves={s["moved_terminals"]}, cost={s["total_cost"]})</option>'
        for idx, s in enumerate(payload["solutions"])
    )
    sol_selector = (
        f'<label class="ctrl"><span>候选方案</span><select id="sel-solution">{sol_opts}</select></label>'
        if len(payload["solutions"]) > 1
        else f'<select id="sel-solution" style="display:none">{sol_opts}</select>'
    )

    legend_items = "".join(
        f'<span class="leg"><i style="background:{v["stroke"]};'
        f'{"border:1px dashed #94a3b8;background:#fff;" if k == "NC" else ""}"></i>{esc(v["label"])}</span>'
        for k, v in (
            ("PWR", SIGNAL_PALETTE["PWR"]),
            ("GND", SIGNAL_PALETTE["GND"]),
            ("UART_TX", SIGNAL_PALETTE["UART_TX"]),
            ("UART_RX", SIGNAL_PALETTE["UART_RX"]),
            ("SPI", SIGNAL_PALETTE["SPI"]),
            ("I2C", SIGNAL_PALETTE["I2C"]),
            ("CAN_DIFF", SIGNAL_PALETTE["CAN_DIFF"]),
            ("SHIELD", SIGNAL_PALETTE["SHIELD"]),
            ("NC", SIGNAL_PALETTE["NC"]),
        )
    )

    replacements = {
        "__ORDER_ID__": esc(order.order_id),
        "/*__VIEWER_CSS__*/": _load_template("wiring_viewer.css").strip(),
        "__ORDER_TITLE__": esc(order.title or "多版本板卡线束兼容审查工作流"),
        "__HOST_BOARD_CONN__": f"{esc(order.host_board_id)}.{esc(order.host_connector_ref)}",
        "__SNAPSHOT_SHORT__": esc(workspace.snapshot_id[:16]),
        "__VERDICT_CLS__": v_cls,
        "__VERDICT__": esc(verdict),
        "__CONT_CLS__": cont_cls,
        "__CONT_STATUS__": esc(cont_status),
        "__EV_CLS__": ev_cls,
        "__EV_TIER__": esc(ev_tier),
        "__RC_CLS__": rc_cls,
        "__RC_LABEL__": esc(rc_label),
        "__MODE_DIFF_CLS__": "active" if payload["default_mode"] == "diff" else "",
        "__MODE_BEFORE_CLS__": "active" if payload["default_mode"] == "before" else "",
        "__MODE_AFTER_CLS__": "active" if payload["default_mode"] == "after" else "",
        "__BOARD_OPTS__": board_opts,
        "__SOL_SELECTOR__": sol_selector,
        "__LEGEND_ITEMS__": legend_items,
        "<!--__INITIAL_SVG__-->": initial_svg,
        "__JSON_BLOB__": _safe_embedded_json(payload),
        "/*__VIEWER_JS__*/": _load_template("wiring_viewer.js").strip(),
    }
    pattern = re.compile("|".join(re.escape(k) for k in replacements))
    return pattern.sub(lambda m: replacements[m.group(0)], _load_template("wiring_viewer.html"))
