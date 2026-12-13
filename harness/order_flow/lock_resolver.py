"""Tagged-union lock payload validator and deterministic visual-to-physical cavity resolver."""

from __future__ import annotations

from typing import Any

from ..contracts import (
    LOCK_KINDS,
    LockConstraint,
    REFERENCE_EDGES,
    TargetSpec,
    VIEW_FACES,
    ViewTransform,
    WorkspaceEvidenceV2,
)
from ..io_utils import IssueV2, is_exact_int
from .end_resolver import infer_part_for_end


def validate_lock_payload(value: Any, source: str) -> tuple[dict[str, Any] | None, IssueV2 | None]:
    """Validate one tagged-union lock payload; structurally forbids mixed physical/visual keys."""
    if not isinstance(value, dict):
        return None, IssueV2("DRAFT_SCHEMA", source, "锁约束值必须为对象")
    kind = value.get("kind")
    if kind not in LOCK_KINDS:
        return None, IssueV2("DRAFT_SCHEMA", source, f"锁约束 kind 必须属于 {LOCK_KINDS}，收到 {kind!r}")
    if kind in ("physical", "empty"):
        allowed = {"kind", "end_id", "connector_ref", "cavities"}
        extra = set(value) - allowed
        if extra:
            return None, IssueV2(
                "DUPLICATE_LOCK_PROJECTION",
                source,
                f"{kind} 锁禁止混写视觉或信号字段: {sorted(extra)}",
            )
        end_id = value.get("end_id")
        cavs = value.get("cavities")
        if not isinstance(end_id, str) or not end_id.strip():
            return None, IssueV2("LOCK_CAVITY", source, "物理/空孔锁需要明确端别 end_id")
        if not isinstance(cavs, list) or not cavs or not all(
            isinstance(c, (str, int)) and not isinstance(c, bool) and str(c).strip() for c in cavs
        ):
            return None, IssueV2("LOCK_CAVITY", source, "物理/空孔锁需要非空孔号列表 cavities")
        norm_cavs = [str(c).strip() for c in cavs]
        return {
            "kind": kind,
            "end_id": end_id.strip().upper(),
            "connector_ref": value.get("connector_ref"),
            "cavities": sorted(dict.fromkeys(norm_cavs)),
        }, None
    if kind == "visual":
        allowed = {"kind", "end_id", "connector_ref", "part_number", "face", "key_orientation", "reference_edge", "position", "row"}
        extra = set(value) - allowed
        if extra:
            return None, IssueV2(
                "DUPLICATE_LOCK_PROJECTION",
                source,
                f"visual 锁禁止写入物理孔号或非法字段: {sorted(extra)}",
            )
        end_id = value.get("end_id")
        pos = value.get("position")
        row = value.get("row")
        if not isinstance(end_id, str) or not end_id.strip():
            return None, IssueV2("VIEW_UNRESOLVED", source, "视觉位置锁缺少端别 end_id")
        if pos is not None and (not is_exact_int(pos) or pos < 1):
            return None, IssueV2("VIEW_UNRESOLVED", source, "视觉位置 position 须为 >=1 的整数")
        if row is not None and (not is_exact_int(row) or row < 1):
            return None, IssueV2("VIEW_UNRESOLVED", source, "视觉排号 row 须为 >=1 的整数")
        ref_edge = value.get("reference_edge")
        if ref_edge is not None and ref_edge not in REFERENCE_EDGES:
            return None, IssueV2("VIEW_UNRESOLVED", source, f"参考边须属于 {REFERENCE_EDGES}，收到 {ref_edge!r}")
        face = value.get("face")
        if face is not None and face not in VIEW_FACES:
            return None, IssueV2("VIEW_UNRESOLVED", source, f"观察面须属于 {VIEW_FACES}，收到 {face!r}")
        return {
            "kind": "visual",
            "end_id": end_id.strip().upper(),
            "connector_ref": value.get("connector_ref"),
            "part_number": value.get("part_number"),
            "face": face,
            "key_orientation": value.get("key_orientation"),
            "reference_edge": ref_edge,
            "position": pos,
            "row": row,
        }, None
    # kind == "signal"
    allowed = {"kind", "signals", "nets", "end_id", "connector_ref"}
    extra = set(value) - allowed
    if extra:
        return None, IssueV2("DRAFT_SCHEMA", source, f"signal 锁禁止混写其他字段: {sorted(extra)}")
    sigs = value.get("signals") or []
    nets = value.get("nets") or []
    if (
        not isinstance(sigs, list)
        or not isinstance(nets, list)
        or (not sigs and not nets)
        or not all(isinstance(s, str) and s.strip() for s in (*sigs, *nets))
    ):
        return None, IssueV2("LOCK_SIGNAL", source, "signal 锁需要非空 signals 或 nets")
    scope = {}
    for name in ("end_id", "connector_ref"):
        raw = value.get(name)
        if raw is not None:
            if not isinstance(raw, str) or not raw.strip():
                return None, IssueV2("LOCK_SIGNAL", source, f"{name} 必须是非空字符串")
            scope[name] = raw.strip().upper() if name == "end_id" else raw.strip()
    return {
        "kind": "signal",
        **scope,
        "signals": sorted({s.strip().upper() for s in sigs}),
        "nets": sorted({n.strip() for n in nets}),
    }, None


def _infer_part_for_end(
    workspace: WorkspaceEvidenceV2,
    end_id: str,
    *,
    host_end_id: str | None = None,
    host_board_id: str | None,
    host_connector_ref: str | None = None,
    target_boards: tuple[str, ...] = (),
    targets: tuple[TargetSpec, ...] = (),
    connector_ref: str | None = None,
    candidate_harnesses: tuple[str, ...] = (),
) -> str | None:
    return infer_part_for_end(
        workspace,
        end_id,
        host_end_id=host_end_id,
        host_board_id=host_board_id,
        host_connector_ref=host_connector_ref,
        target_boards=target_boards,
        targets=targets,
        connector_ref=connector_ref,
        candidate_harnesses=candidate_harnesses,
    )


def resolve_visual_lock(
    lock_data: dict[str, Any],
    workspace: WorkspaceEvidenceV2,
    *,
    host_board_id: str | None = None,
    host_connector_ref: str | None = None,
    host_end_id: str | None = None,
    target_boards: tuple[str, ...] = (),
    targets: tuple[TargetSpec, ...] = (),
    candidate_harnesses: tuple[str, ...] = (),
    source: str = "order#locks",
    quote: str | None = None,
    turn: int | None = None,
) -> tuple[LockConstraint | None, IssueV2 | None]:
    """Deterministically resolve a visual lock against WorkspaceEvidenceV2 views."""
    end_id = lock_data["end_id"]
    connector_ref = lock_data.get("connector_ref")
    part_number = lock_data.get("part_number") or _infer_part_for_end(
        workspace,
        end_id,
        host_end_id=host_end_id,
        host_board_id=host_board_id,
        host_connector_ref=host_connector_ref,
        target_boards=target_boards,
        targets=targets,
        connector_ref=connector_ref,
        candidate_harnesses=candidate_harnesses,
    )
    face = lock_data.get("face")
    key_orientation = lock_data.get("key_orientation")
    ref_edge = lock_data.get("reference_edge")
    position = lock_data.get("position")
    row = lock_data.get("row") or 1

    catalog = workspace.connector_catalog_map()
    if part_number and part_number in catalog:
        spec = catalog[part_number]
        if spec.keying.symmetric_ambiguous or not spec.keying.polarized:
            return None, IssueV2(
                "SYMMETRIC_CONNECTOR",
                source,
                f"连接器 {part_number} 无防呆或对称易反插，禁止按视觉相对位置推算孔号，请直接确认物理孔号。",
            )
    if not part_number or not face or not key_orientation or not ref_edge or position is None:
        return None, IssueV2(
            "VIEW_UNRESOLVED",
            source,
            "请给出物理孔号，或补齐受支持的连接器料号、观察面、防呆朝向与计数方向。",
        )

    view: ViewTransform | None = workspace.find_view(part_number, face, key_orientation, reference_edge=ref_edge)
    resolved: str | None = None
    view_source = ""
    if view is not None:
        resolved = view.resolve_position(position, row=row)
        view_source = view.source
    elif ref_edge == "right":
        left_view = workspace.find_view(part_number, face, key_orientation, reference_edge="left")
        if left_view is not None and left_view.row_count == 1:
            cols = len(left_view.cavity_order)
            if 1 <= position <= cols and row == 1:
                resolved = left_view.resolve_position(cols + 1 - position, row=1)
                view_source = f"{left_view.source} (mirrored right-to-left)"
    if resolved is None:
        return None, IssueV2(
            "VIEW_UNRESOLVED",
            source,
            f"工作区视图证据不支持 {part_number}/{face}/{key_orientation}/{ref_edge}[row={row},pos={position}]。",
        )
    return (
        LockConstraint(
            kind="visual",
            end_id=end_id,
            connector_ref=connector_ref,
            part_number=part_number,
            face=face,
            key_orientation=key_orientation,
            reference_edge=ref_edge,
            position=position,
            row=row,
            resolved_cavity=resolved,
            source=view_source,
            quote=quote,
            turn=turn,
        ),
        None,
    )
