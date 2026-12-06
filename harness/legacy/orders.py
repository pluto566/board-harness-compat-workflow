"""Normalize declared inventory, physical locks and the supported work order."""

from dataclasses import dataclass

from .evidence import HEADER, Stock
from .snapshot import BOARDS, CAVITIES, VIEW_TABLE, inventory_path, require

ORDER_FIELDS = {"harness_id", "required_boards", "movable_ends", "locks", "max_moved", "visual_refs"}
CASE_FIELDS = {"id", "title", "work_order", "harness", "required_boards", "movable_ends",
               "locked_cavities", "max_moved", "visual_refs", "expected"}


@dataclass(frozen=True)
class ResolvedLock:
    end: str
    part_number: str
    face: str
    key_orientation: str
    position_from_left: int
    cavity: int
    source: str


@dataclass(frozen=True)
class Order:
    stock: Stock
    targets: tuple[str, ...]
    move_b: bool
    locks_a: frozenset[int]
    locks_b: frozenset[int]
    max_moved: int | None
    visual_locks: tuple[ResolvedLock, ...]


def _stock(harness_id, evidence, source):
    require(isinstance(harness_id, str) and harness_id in evidence.inventory,
            "UNKNOWN_INVENTORY", source, f"需要受控库存线束编号，收到 {harness_id!r}")
    return evidence.inventory[harness_id]


def migrate_case(case, evidence, source):
    require(isinstance(case, dict) and case.keys() <= CASE_FIELDS,
            "ORDER_SCHEMA", source, "旧案例包含未知字段或缺少对象")
    harness = case.get("harness")
    require(isinstance(harness, dict) and set(harness) == {"name", "a_board", "initial_mapping"}
            and harness["a_board"] == "mainA",
            "LEGACY_INVENTORY", f"{source}#harness", "旧案例需声明库存、主板和完整原始线序")
    stock = _stock(harness["name"], evidence, f"{source}#harness.name")
    initial = harness["initial_mapping"]
    expected = dict(zip(map(str, CAVITIES), stock.mapping))
    require(isinstance(initial, dict) and all(type(v) is int for v in initial.values()) and initial == expected,
            "LEGACY_INVENTORY", f"{source}#harness.initial_mapping",
            f"旧案例声明的线序与 {inventory_path(stock.harness_id)} 不一致")
    return {
        "harness_id": stock.harness_id,
        "required_boards": case.get("required_boards"),
        "movable_ends": case.get("movable_ends"),
        "locks": [{"end": "B", "cavities": case.get("locked_cavities", [])}],
        "max_moved": case.get("max_moved"),
        "visual_refs": case.get("visual_refs", []),
    }


def _physical_locks(value, source):
    locks = {"A": set(), "B": set()}
    require(isinstance(value, list), "LOCK_CAVITY", source, "锁孔需按端别声明物理孔号")
    for i, ref in enumerate(value):
        location = f"{source}[{i}]"
        require(isinstance(ref, dict) and ref.keys() == {"end", "cavities"} and ref["end"] in ("A", "B"),
                "LOCK_CAVITY", location, "需要 A/B 端和 cavities")
        cavities = ref["cavities"]
        require(isinstance(cavities, list) and all(type(c) is int and c in CAVITIES for c in cavities),
                "LOCK_CAVITY", f"{location}.cavities", "物理孔号须为 1–4 的整数")
        locks[ref["end"]].update(cavities)
    return locks


def _visual_locks(value, evidence, source):
    require(isinstance(value, list), "VIEW_UNRESOLVED", source, "观察位置需单独声明")
    fields = {"end", "part_number", "face", "key_orientation", "position_from_left"}
    for i, ref in enumerate(value):
        location = f"{source}[{i}]"
        question = (f"请给出物理孔号，或提供 {VIEW_TABLE} 支持的料号、观察面和防呆特征朝向。")
        require(isinstance(ref, dict) and ref.keys() <= fields and ref.get("end") in ("A", "B"),
                "VIEW_UNRESOLVED", location, question)
        part = ref.get("part_number", HEADER)
        face, orientation, position = (ref.get(k) for k in ("face", "key_orientation", "position_from_left"))
        require(all(isinstance(v, str) and v for v in (part, face, orientation))
                and type(position) is int and position in CAVITIES,
                "VIEW_UNRESOLVED", location, question)
        view = evidence.views.get((part, face, orientation, position))
        require(view is not None, "VIEW_UNRESOLVED", location, question)
        yield ResolvedLock(ref["end"], part, face, orientation, position, view.cavity, view.source)


def normalize_order(draft, evidence, source):
    require(isinstance(draft, dict) and draft.keys() <= ORDER_FIELDS,
            "ORDER_SCHEMA", source, "工单包含未知字段或缺少对象")
    stock = _stock(draft.get("harness_id"), evidence, f"{source}#harness_id")
    targets = draft.get("required_boards")
    require(isinstance(targets, list) and bool(targets) and all(b in BOARDS[1:] for b in targets)
            and len(set(targets)) == len(targets),
            "TARGET_BOARDS", f"{source}#required_boards", "需要非空、无重复的 subB0/subB1 明确目标")
    ends = draft.get("movable_ends")
    require(ends in ([], ["B"]), "MOVE_SCOPE", f"{source}#movable_ends", "请明确禁止改针或只允许改 B 端")
    limit = draft.get("max_moved")
    require(limit is None or (type(limit) is int and limit >= 0),
            "MOVE_LIMIT", f"{source}#max_moved", "移动上限须为非负整数或省略")
    physical = _physical_locks(draft.get("locks", []), f"{source}#locks")
    visual = tuple(_visual_locks(draft.get("visual_refs", []), evidence, f"{source}#visual_refs"))
    for ref in visual:
        physical[ref.end].add(ref.cavity)
    return Order(stock, tuple(targets), ends == ["B"], frozenset(physical["A"]), frozenset(physical["B"]),
                 limit, visual)
