"""V2 work-order & draft schemas, dynamic workspace vocabulary, and strict JSON Schema generation."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ..contracts import (
    CostModel,
    LOCK_KINDS,
    LockConstraint,
    REFERENCE_EDGES,
    SCHEMA_WORK_ORDER_V2,
    TargetSpec,
    VIEW_FACES,
    ViewTransform,
    WorkOrderV2,
    WorkspaceEvidenceV2,
)
from ..io_utils import IssueV2, is_exact_int

SCHEMA_ORDER_DRAFT_V2 = "order-draft/2"
SCHEMA_DIALOG_REVISION_V2 = "dialog-revision/2"
SCHEMA_PATCH_OP_V2 = "order-patch/2"
SCHEMA_EVAL_REPORT_V2 = "evaluation-report/2"

VALID_INVENTORY_MODES = ("specific", "candidate_pool", "auto_select", "new_build_allowed")
VALID_TARGET_REQUIREMENTS = ("required", "optional", "preferred")
VALID_PATCH_OPS = ("set", "add", "remove", "relax", "resolve_uncertainty")
VALID_UNCERTAINTY_REASONS = (
    "MISSING_VIEW_FRAME",
    "AMBIGUOUS_REF",
    "CONFLICT",
    "UNSUPPORTED",
    "UNRECOGNIZED",
    "SYMMETRIC_CONNECTOR",
)
VALID_OBJECTIVES = ("min_moves", "min_cost", "prefer_reuse", "min_risk")

DRAFT_TOP_KEYS = frozenset({
    "schema",
    "host_board",
    "host_connector",
    "targets",
    "inventory_mode",
    "candidate_harnesses",
    "movable_ends",
    "max_moved",
    "max_moved_by_end",
    "cost_preferences",
    "locks",
    "protected_signals_add",
    "operations",
    "uncertainties",
})


@dataclass(frozen=True)
class WorkspaceVocabulary:
    """Dynamic domain vocabulary extracted from a verified WorkspaceEvidenceV2."""

    host_boards: tuple[str, ...]
    target_boards: tuple[str, ...]
    all_boards: tuple[str, ...]
    board_aliases: dict[str, str]
    connectors_by_board: dict[str, tuple[str, ...]]
    cavities_by_board_conn: dict[tuple[str, str], tuple[str, ...]]
    all_cavities: tuple[str, ...]
    harnesses: tuple[str, ...]
    end_ids: tuple[str, ...]
    part_numbers: tuple[str, ...]
    view_faces: tuple[str, ...]
    key_orientations: tuple[str, ...]
    signals: tuple[str, ...]
    nets: tuple[str, ...]
    protected_signals: frozenset[str]
    symmetric_parts: frozenset[str]

    def resolve_board(self, raw: str) -> str | None:
        if not isinstance(raw, str):
            return None
        key = raw.strip()
        if key in self.board_aliases:
            return self.board_aliases[key]
        return self.board_aliases.get(key.casefold())

    def default_host_board(self) -> str | None:
        if len(self.host_boards) == 1:
            return self.host_boards[0]
        return self.host_boards[0] if self.host_boards else (self.all_boards[0] if self.all_boards else None)

    def default_connector_for(self, board_id: str) -> str | None:
        conns = self.connectors_by_board.get(board_id, ())
        return conns[0] if len(conns) == 1 else None

    def prompt_summary(self) -> str:
        lines = [
            f"主板候选: {', '.join(self.host_boards) or '无'}",
            f"目标板候选: {', '.join(self.target_boards) or '无'}",
            f"库存线束候选: {', '.join(self.harnesses) or '无'}",
            f"连接器料号: {', '.join(self.part_numbers) or '无'}",
            f"可用端别: {', '.join(self.end_ids) or 'A, B'}",
            f"受支持观察面: {', '.join(self.view_faces)}",
            f"受支持防呆朝向: {', '.join(self.key_orientations) or '未登记'}",
            f"信号/协议词表: {', '.join(self.signals) or '无'}",
            f"基础保护信号(不可取消): {', '.join(sorted(self.protected_signals)) or '无'}",
        ]
        return "\n".join(lines)


def extract_vocabulary(workspace: WorkspaceEvidenceV2) -> WorkspaceVocabulary:
    """Build dynamic board/connector/harness/view/signal vocabulary from workspace evidence."""
    host_boards: list[str] = []
    target_boards: list[str] = []
    all_boards: list[str] = []
    board_aliases: dict[str, str] = {}
    connectors_by_board: dict[str, tuple[str, ...]] = {}
    cavities_by_board_conn: dict[tuple[str, str], tuple[str, ...]] = {}
    all_cavities: list[str] = []
    signals: set[str] = set(workspace.protected_signals)
    nets: set[str] = set()

    for board in workspace.boards:
        bid = board.board_id
        all_boards.append(bid)
        if board.role == "host":
            host_boards.append(bid)
        else:
            target_boards.append(bid)
        aliases = {bid, bid.casefold()}
        if bid.startswith("sub") and len(bid) > 3:
            short = bid[3:]
            aliases.update({short, short.casefold()})
        for alias in aliases:
            board_aliases.setdefault(alias, bid)
        conns: list[str] = []
        for conn in board.connectors:
            conns.append(conn.connector_ref)
            cavs = tuple(pin.cavity_id for pin in conn.pins)
            cavities_by_board_conn[(bid, conn.connector_ref)] = cavs
            for cav in cavs:
                if cav not in all_cavities:
                    all_cavities.append(cav)
            for pin in conn.pins:
                nets.add(pin.net_name)
                if pin.electrical.signal_name:
                    signals.add(pin.electrical.signal_name)
                if pin.electrical.protocol:
                    signals.add(pin.electrical.protocol)
                if pin.electrical.bus_group:
                    signals.add(pin.electrical.bus_group)
        connectors_by_board[bid] = tuple(conns)

    harnesses = tuple(h.harness_id for h in workspace.inventory)
    end_set: set[str] = {"A", "B"}
    for h in workspace.inventory:
        for end in h.ends:
            end_set.add(end.end_id)

    part_numbers: list[str] = []
    orientations: set[str] = set()
    symmetric: set[str] = set()
    for spec in workspace.connectors:
        part_numbers.append(spec.part_number)
        if spec.keying.key_feature:
            orientations.add(spec.keying.key_feature)
        if spec.keying.symmetric_ambiguous or not spec.keying.polarized:
            symmetric.add(spec.part_number)
        for view in spec.views:
            orientations.add(view.key_orientation)
        for cav in spec.cavities:
            if cav.cavity_id not in all_cavities:
                all_cavities.append(cav.cavity_id)

    return WorkspaceVocabulary(
        host_boards=tuple(host_boards),
        target_boards=tuple(target_boards),
        all_boards=tuple(all_boards),
        board_aliases=board_aliases,
        connectors_by_board=connectors_by_board,
        cavities_by_board_conn=cavities_by_board_conn,
        all_cavities=tuple(all_cavities),
        harnesses=harnesses,
        end_ids=tuple(sorted(end_set)),
        part_numbers=tuple(part_numbers),
        view_faces=VIEW_FACES,
        key_orientations=tuple(sorted(orientations)),
        signals=tuple(sorted(signals)),
        nets=tuple(sorted(nets)),
        protected_signals=workspace.protected_signals,
        symmetric_parts=frozenset(symmetric),
    )


def _quoted_schema(value_schema: dict[str, Any], *, nullable: bool = True) -> dict[str, Any]:
    claim = {
        "type": "object",
        "properties": {
            "value": value_schema,
            "quote": {"type": "string", "minLength": 1},
            "turn": {"type": "integer", "minimum": 1},
        },
        "required": ["value", "quote", "turn"],
        "additionalProperties": False,
    }
    return {"anyOf": [claim, {"type": "null"}]} if nullable else claim


def build_draft_json_schema(workspace: WorkspaceEvidenceV2) -> dict[str, Any]:
    """Generate a strict JSON Schema for order-draft/2 dynamically tailored to workspace."""
    vocab = extract_vocabulary(workspace)
    physical_lock_val = {
        "type": "object",
        "properties": {
            "kind": {"const": "physical"},
            "end_id": {"type": "string", "minLength": 1},
            "connector_ref": {"type": ["string", "null"]},
            "cavities": {"type": "array", "items": {"type": "string", "minLength": 1}, "minItems": 1},
        },
        "required": ["kind", "end_id", "connector_ref", "cavities"],
        "additionalProperties": False,
    }
    empty_lock_val = {
        "type": "object",
        "properties": {
            "kind": {"const": "empty"},
            "end_id": {"type": "string", "minLength": 1},
            "connector_ref": {"type": ["string", "null"]},
            "cavities": {"type": "array", "items": {"type": "string", "minLength": 1}, "minItems": 1},
        },
        "required": ["kind", "end_id", "connector_ref", "cavities"],
        "additionalProperties": False,
    }
    visual_lock_val = {
        "type": "object",
        "properties": {
            "kind": {"const": "visual"},
            "end_id": {"type": "string", "minLength": 1},
            "connector_ref": {"type": ["string", "null"]},
            "part_number": {"type": ["string", "null"]},
            "face": {"anyOf": [{"type": "string", "enum": list(VIEW_FACES)}, {"type": "null"}]},
            "key_orientation": {
                "anyOf": (
                    [{"type": "string", "enum": list(vocab.key_orientations)}, {"type": "null"}]
                    if vocab.key_orientations
                    else [{"type": "string"}, {"type": "null"}]
                )
            },
            "reference_edge": {"type": "string", "enum": list(REFERENCE_EDGES)},
            "position": {"type": "integer", "minimum": 1},
            "row": {"type": ["integer", "null"], "minimum": 1},
        },
        "required": [
            "kind", "end_id", "connector_ref", "part_number", "face",
            "key_orientation", "reference_edge", "position", "row",
        ],
        "additionalProperties": False,
    }
    signal_lock_val = {
        "type": "object",
        "properties": {
            "kind": {"const": "signal"},
            "signals": {"type": "array", "items": {"type": "string", "minLength": 1}},
            "nets": {"type": "array", "items": {"type": "string", "minLength": 1}},
        },
        "required": ["kind", "signals", "nets"],
        "additionalProperties": False,
    }
    lock_claim = _quoted_schema(
        {"anyOf": [physical_lock_val, empty_lock_val, visual_lock_val, signal_lock_val]},
        nullable=False,
    )
    target_item = {
        "type": "object",
        "properties": {
            "board_id": {"type": "string", "minLength": 1},
            "connector_ref": {"type": ["string", "null"]},
            "end_id": {"type": ["string", "null"]},
            "requirement": {"type": "string", "enum": list(VALID_TARGET_REQUIREMENTS)},
            "compat_group": {"type": "string", "minLength": 1},
        },
        "required": ["board_id", "connector_ref", "end_id", "requirement", "compat_group"],
        "additionalProperties": False,
    }
    cost_pref = {
        "type": "object",
        "properties": {
            "objective": {"type": "string", "enum": list(VALID_OBJECTIVES)},
            "end_weights": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "end_id": {"type": "string", "minLength": 1},
                        "weight": {"type": "integer", "minimum": 0},
                    },
                    "required": ["end_id", "weight"],
                    "additionalProperties": False,
                },
            },
            "allow_add_wire": {"type": "boolean"},
            "allow_park_wire": {"type": "boolean"},
            "allow_rehouse": {"type": "boolean"},
            "allow_adapter": {"type": "boolean"},
        },
        "required": ["objective", "end_weights", "allow_add_wire", "allow_park_wire", "allow_rehouse", "allow_adapter"],
        "additionalProperties": False,
    }
    patch_op_claim = _quoted_schema(
        {
            "type": "object",
            "properties": {
                "op": {"type": "string", "enum": list(VALID_PATCH_OPS)},
                "field": {"type": "string", "minLength": 1},
                "value": {},
                "target_quote": {"type": ["string", "null"]},
            },
            "required": ["op", "field", "value", "target_quote"],
            "additionalProperties": False,
        },
        nullable=False,
    )
    uncertainty_item = {
        "type": "object",
        "properties": {
            "field": {"type": "string", "minLength": 1},
            "reason_code": {"type": "string", "enum": list(VALID_UNCERTAINTY_REASONS)},
            "quote": {"type": "string", "minLength": 1},
            "turn": {"type": "integer", "minimum": 1},
            "detail": {"type": ["string", "null"]},
        },
        "required": ["field", "reason_code", "quote", "turn", "detail"],
        "additionalProperties": False,
    }
    return {
        "type": "object",
        "properties": {
            "schema": {"const": SCHEMA_ORDER_DRAFT_V2},
            "host_board": _quoted_schema({"type": "string", "minLength": 1}),
            "host_connector": _quoted_schema({"type": "string", "minLength": 1}),
            "targets": _quoted_schema({"type": "array", "items": target_item, "minItems": 1}),
            "inventory_mode": _quoted_schema({"type": "string", "enum": list(VALID_INVENTORY_MODES)}),
            "candidate_harnesses": _quoted_schema({"type": "array", "items": {"type": "string", "minLength": 1}}),
            "movable_ends": _quoted_schema({"type": "array", "items": {"type": "string", "minLength": 1}}),
            "max_moved": _quoted_schema({"type": "integer", "minimum": 0}),
            "max_moved_by_end": {
                "type": "array",
                "items": _quoted_schema(
                    {
                        "type": "object",
                        "properties": {
                            "end_id": {"type": "string", "minLength": 1},
                            "limit": {"type": "integer", "minimum": 0},
                        },
                        "required": ["end_id", "limit"],
                        "additionalProperties": False,
                    },
                    nullable=False,
                ),
            },
            "cost_preferences": _quoted_schema(cost_pref),
            "locks": {"type": "array", "items": lock_claim},
            "protected_signals_add": {
                "type": "array",
                "items": _quoted_schema({"type": "string", "minLength": 1}, nullable=False),
            },
            "operations": {"type": "array", "items": patch_op_claim},
            "uncertainties": {"type": "array", "items": uncertainty_item},
        },
        "required": sorted(DRAFT_TOP_KEYS),
        "additionalProperties": False,
    }


def empty_draft_v2() -> dict[str, Any]:
    """Return a clean empty order-draft/2 skeleton."""
    return {
        "schema": SCHEMA_ORDER_DRAFT_V2,
        "host_board": None,
        "host_connector": None,
        "targets": None,
        "inventory_mode": None,
        "candidate_harnesses": None,
        "movable_ends": None,
        "max_moved": None,
        "max_moved_by_end": [],
        "cost_preferences": None,
        "locks": [],
        "protected_signals_add": [],
        "operations": [],
        "uncertainties": [],
    }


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
    allowed = {"kind", "signals", "nets"}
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
    return {
        "kind": "signal",
        "signals": sorted({s.strip().upper() for s in sigs}),
        "nets": sorted({n.strip() for n in nets}),
    }, None


def _infer_part_for_end(
    workspace: WorkspaceEvidenceV2,
    end_id: str,
    *,
    host_board_id: str | None,
    target_boards: tuple[str, ...],
    connector_ref: str | None,
) -> str | None:
    candidates: set[str] = set()
    board_ids = (host_board_id,) if end_id == "A" and host_board_id else target_boards
    bmap = workspace.board_map()
    for bid in board_ids:
        board = bmap.get(bid)
        if board is None:
            continue
        for conn in board.connectors:
            if connector_ref is None or conn.connector_ref == connector_ref:
                candidates.add(conn.part_number)
    if len(candidates) == 1:
        return next(iter(candidates))
    return None


def resolve_visual_lock(
    lock_data: dict[str, Any],
    workspace: WorkspaceEvidenceV2,
    *,
    host_board_id: str | None = None,
    target_boards: tuple[str, ...] = (),
    source: str = "order#locks",
    quote: str | None = None,
    turn: int | None = None,
) -> tuple[LockConstraint | None, IssueV2 | None]:
    """Deterministically resolve a visual lock against WorkspaceEvidenceV2 views."""
    end_id = lock_data["end_id"]
    connector_ref = lock_data.get("connector_ref")
    part_number = lock_data.get("part_number") or _infer_part_for_end(
        workspace, end_id, host_board_id=host_board_id, target_boards=target_boards, connector_ref=connector_ref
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
        # Exact 1D mathematical mirror when the same (part, face, key_orientation) has a verified left view.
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


def _valid_cavities_for_end(
    workspace: WorkspaceEvidenceV2,
    end_id: str,
    *,
    host_board_id: str | None,
    host_connector_ref: str,
    targets: list[TargetSpec],
) -> set[str]:
    cavities: set[str] = set()
    bmap = workspace.board_map()
    if end_id == "A" and host_board_id and host_board_id in bmap:
        conn = bmap[host_board_id].connector_map().get(host_connector_ref)
        if conn is not None:
            cavities.update(p.cavity_id for p in conn.pins)
    else:
        for tgt in targets:
            if tgt.end_id == end_id and tgt.board_id in bmap:
                conn = bmap[tgt.board_id].connector_map().get(tgt.connector_ref)
                if conn is not None:
                    cavities.update(p.cavity_id for p in conn.pins)
    if not cavities:
        for spec in workspace.connectors:
            cavities.update(spec.cavity_ids())
    return cavities


def build_work_order_v2(
    state: dict[str, Any],
    workspace: WorkspaceEvidenceV2,
    *,
    order_id: str,
    raw_text: str = "",
    source: str = "order-v2",
) -> tuple[WorkOrderV2 | None, list[IssueV2]]:
    """Non-fail-fast normalizer: collects ALL missing/invalid/ambiguous issues in one pass."""
    vocab = extract_vocabulary(workspace)
    issues: list[IssueV2] = []
    bmap = workspace.board_map()
    imap = workspace.inventory_map()

    # 1. Host board & connector
    host_raw = state.get("host_board")
    host_board_id = vocab.resolve_board(host_raw) if host_raw else vocab.default_host_board()
    if not host_board_id or host_board_id not in bmap:
        issues.append(IssueV2("UNKNOWN_HOST_BOARD", f"{source}#host_board", f"无法识别主板 {host_raw!r}"))
    host_conn = state.get("host_connector")
    if host_board_id and host_board_id in bmap:
        conns = vocab.connectors_by_board.get(host_board_id, ())
        if not host_conn:
            host_conn = conns[0] if len(conns) == 1 else None
            if not host_conn:
                issues.append(IssueV2("MISSING_HOST_CONNECTOR", f"{source}#host_connector", f"主板 {host_board_id} 存在多个连接器，请明确位号"))
        elif host_conn not in conns:
            issues.append(IssueV2("UNKNOWN_CONNECTOR", f"{source}#host_connector", f"主板 {host_board_id} 不存在连接器 {host_conn!r}"))
    host_conn_ref = host_conn or "J1"

    # 2. Target boards
    raw_targets = state.get("targets")
    parsed_targets: list[TargetSpec] = []
    if not raw_targets:
        issues.append(IssueV2("TARGET_BOARDS", f"{source}#targets", "缺少明确的目标子板版本"))
    else:
        seen_target_keys: set[tuple[str, str, str]] = set()
        for idx, item in enumerate(raw_targets):
            raw_bid = item["board_id"] if isinstance(item, dict) else str(item)
            resolved_bid = vocab.resolve_board(raw_bid)
            if not resolved_bid or resolved_bid not in bmap:
                issues.append(IssueV2("UNKNOWN_BOARD", f"{source}#targets[{idx}]", f"工作区未登记目标板 {raw_bid!r}"))
                continue
            conns = vocab.connectors_by_board.get(resolved_bid, ())
            cref = item.get("connector_ref") if isinstance(item, dict) else None
            if not cref:
                if len(conns) == 1:
                    cref = conns[0]
                else:
                    issues.append(IssueV2("MISSING_CONNECTOR", f"{source}#targets[{idx}]", f"目标板 {resolved_bid} 存在多个连接器，请明确位号"))
                    continue
            elif cref not in conns:
                issues.append(IssueV2("UNKNOWN_CONNECTOR", f"{source}#targets[{idx}]", f"目标板 {resolved_bid} 不存在连接器 {cref!r}"))
                continue
            end_id = ((item.get("end_id") if isinstance(item, dict) else None) or "B").upper()
            req_level = (item.get("requirement") if isinstance(item, dict) else None) or "required"
            group = (item.get("compat_group") if isinstance(item, dict) else None) or "default"
            key = (resolved_bid, cref, group)
            if key in seen_target_keys:
                issues.append(IssueV2("TARGET_BOARDS", f"{source}#targets[{idx}]", f"目标板 {resolved_bid}.{cref} 重复声明"))
                continue
            seen_target_keys.add(key)
            parsed_targets.append(
                TargetSpec(
                    board_id=resolved_bid,
                    connector_ref=cref,
                    end_id=end_id,
                    requirement=req_level,
                    compat_group=group,
                    host_board_id=host_board_id,
                    host_connector_ref=host_conn_ref,
                )
            )

    # 3. Inventory policy & candidate harnesses
    inv_mode = state.get("inventory_mode")
    cand_raw = state.get("candidate_harnesses")
    if inv_mode is None:
        if cand_raw is None:
            inv_mode = "specific"
        elif len(cand_raw) == 1:
            inv_mode = "specific"
        elif len(cand_raw) > 1:
            inv_mode = "candidate_pool"
        else:
            inv_mode = "auto_select"
    if inv_mode not in VALID_INVENTORY_MODES:
        issues.append(IssueV2("INVENTORY_POLICY", f"{source}#inventory_mode", f"不支持的库存模式 {inv_mode!r}"))
    cand_harnesses: list[str] = []
    if inv_mode in ("specific", "candidate_pool"):
        if not cand_raw:
            issues.append(IssueV2("UNKNOWN_INVENTORY", f"{source}#candidate_harnesses", "请明确库存线束编号，或指定自动选型"))
        else:
            for hid in cand_raw:
                if hid not in imap:
                    issues.append(IssueV2("UNKNOWN_INVENTORY", f"{source}#candidate_harnesses", f"工作区未登记库存线束 {hid!r}"))
                elif hid not in cand_harnesses:
                    cand_harnesses.append(hid)
    else:
        cand_harnesses = list(cand_raw) if cand_raw else list(vocab.harnesses)
        for hid in list(cand_harnesses):
            if hid not in imap:
                issues.append(IssueV2("UNKNOWN_INVENTORY", f"{source}#candidate_harnesses", f"工作区未登记库存线束 {hid!r}"))

    # 4. Movable ends
    movable_raw = state.get("movable_ends")
    movable_ends: frozenset[str] = frozenset()
    if movable_raw is None:
        issues.append(IssueV2("MOVE_SCOPE", f"{source}#movable_ends", "请明确禁止改针或允许改针的端别"))
    else:
        valid_ends = set(vocab.end_ids)
        normalized_ends = [str(e).strip().upper() for e in movable_raw]
        bad_ends = [e for e in normalized_ends if e not in valid_ends]
        if bad_ends:
            issues.append(IssueV2("MOVE_SCOPE", f"{source}#movable_ends", f"未知改针端别 {bad_ends}，可用端别为 {sorted(valid_ends)}"))
        movable_ends = frozenset(normalized_ends)

    # 5. Move limits
    max_moved = state.get("max_moved")
    if max_moved is not None and (not is_exact_int(max_moved) or max_moved < 0):
        issues.append(IssueV2("MOVE_LIMIT", f"{source}#max_moved", "全局移动上限须为非负整数"))
    by_end_pairs: list[tuple[str, int]] = []
    for item in state.get("max_moved_by_end", ()):
        eid = str(item["end_id"]).strip().upper()
        lim = item["limit"]
        if not is_exact_int(lim) or lim < 0:
            issues.append(IssueV2("MOVE_LIMIT", f"{source}#max_moved_by_end", f"{eid} 端移动上限须为非负整数"))
        else:
            by_end_pairs.append((eid, lim))

    # 6. Locks (tagged union: physical | empty | visual | signal)
    resolved_locks: list[LockConstraint] = []
    target_board_ids = tuple(t.board_id for t in parsed_targets)
    for idx, entry in enumerate(state.get("locks", ())):
        lval = entry["value"] if isinstance(entry, dict) and "value" in entry else entry
        lquote = entry.get("quote") if isinstance(entry, dict) else None
        lturn = entry.get("turn") if isinstance(entry, dict) else None
        norm_lock, err = validate_lock_payload(lval, f"{source}#locks[{idx}]")
        if err is not None:
            issues.append(err)
            continue
        assert norm_lock is not None
        kind = norm_lock["kind"]
        if kind in ("physical", "empty"):
            valid_cavs = _valid_cavities_for_end(
                workspace,
                norm_lock["end_id"],
                host_board_id=host_board_id,
                host_connector_ref=host_conn_ref,
                targets=parsed_targets,
            )
            bad_cavs = [c for c in norm_lock["cavities"] if c not in valid_cavs]
            if bad_cavs:
                issues.append(
                    IssueV2(
                        "LOCK_CAVITY",
                        f"{source}#locks[{idx}]",
                        f"{norm_lock['end_id']} 端孔号 {bad_cavs} 超出工作区有效孔位 {sorted(valid_cavs)}",
                    )
                )
                continue
            resolved_locks.append(
                LockConstraint(
                    kind=kind,
                    end_id=norm_lock["end_id"],
                    connector_ref=norm_lock.get("connector_ref"),
                    cavities=tuple(norm_lock["cavities"]),
                    source=f"{source}#locks[{idx}]",
                    quote=lquote,
                    turn=lturn,
                )
            )
        elif kind == "visual":
            vis_lock, vis_err = resolve_visual_lock(
                norm_lock,
                workspace,
                host_board_id=host_board_id,
                target_boards=target_board_ids,
                source=f"{source}#locks[{idx}]",
                quote=lquote,
                turn=lturn,
            )
            if vis_err is not None:
                issues.append(vis_err)
            elif vis_lock is not None:
                resolved_locks.append(vis_lock)
        else:
            resolved_locks.append(
                LockConstraint(
                    kind="signal",
                    signals=tuple(norm_lock["signals"]),
                    nets=tuple(norm_lock["nets"]),
                    source=f"{source}#locks[{idx}]",
                    quote=lquote,
                    turn=lturn,
                )
            )

    # 7. Detect contradictory physical + empty locks on the exact same (end_id, cavity)
    phys_by_end: dict[str, set[str]] = {}
    empty_by_end: dict[str, set[str]] = {}
    for lk in resolved_locks:
        if lk.kind == "physical" and lk.end_id:
            phys_by_end.setdefault(lk.end_id, set()).update(lk.cavities)
        elif lk.kind == "visual" and lk.end_id and lk.resolved_cavity:
            phys_by_end.setdefault(lk.end_id, set()).add(lk.resolved_cavity)
        elif lk.kind == "empty" and lk.end_id:
            empty_by_end.setdefault(lk.end_id, set()).update(lk.cavities)
    for eid in sorted(set(phys_by_end) & set(empty_by_end)):
        overlap = sorted(phys_by_end[eid] & empty_by_end[eid])
        if overlap:
            issues.append(
                IssueV2("LOCK_CONFLICT", f"{source}#locks", f"{eid} 端孔位 {overlap} 同时被锁原线和锁空孔，约束自相矛盾")
            )

    # 8. Cost preferences & monotonic protected signals
    cpref = state.get("cost_preferences") or {}
    end_weights = tuple(
        (str(w["end_id"]).strip().upper(), int(w["weight"]))
        for w in cpref.get("end_weights", ())
        if isinstance(w, dict) and "end_id" in w and is_exact_int(w.get("weight"))
    )
    cost_model = CostModel(
        end_weights=end_weights,
        objective=cpref.get("objective", "min_moves") if cpref.get("objective") in VALID_OBJECTIVES else "min_moves",
    )
    protected = workspace.protected_signals | frozenset(
        str(s).strip().upper() for s in state.get("protected_signals_add", ()) if str(s).strip()
    )

    if issues:
        return None, issues

    assert host_board_id is not None
    order = WorkOrderV2(
        order_id=order_id,
        host_board_id=host_board_id,
        targets=tuple(parsed_targets),
        host_connector_ref=host_conn_ref,
        host_end_id="A",
        inventory_mode=inv_mode,
        candidate_harnesses=tuple(cand_harnesses),
        movable_ends=movable_ends,
        locks=tuple(resolved_locks),
        protected_signals=protected,
        max_moved=max_moved,
        max_moved_by_end=tuple(by_end_pairs),
        allow_add_wire=bool(cpref.get("allow_add_wire", False)),
        allow_park_wire=bool(cpref.get("allow_park_wire", False)),
        allow_rehouse=bool(cpref.get("allow_rehouse", False)),
        allow_adapter=bool(cpref.get("allow_adapter", False)),
        cost_model=cost_model,
        raw_text=raw_text,
        source=source,
    )
    return order, []
