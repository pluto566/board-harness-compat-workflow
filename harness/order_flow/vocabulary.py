"""V2 work-order & draft constants, dynamic workspace vocabulary, and strict JSON Schema generation."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ..contracts import (
    REFERENCE_EDGES,
    VIEW_FACES,
    WorkspaceEvidenceV2,
)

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
