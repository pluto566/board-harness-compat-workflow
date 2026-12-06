"""Ground M3 order drafts in the operator's original turns."""

import re
from dataclasses import dataclass

from .evidence import HEADER
from .snapshot import BOARDS, CAVITIES, INVENTORY, ConfirmationRequired, require


SCALARS = ("harness_id", "required_boards", "movable_ends", "locks", "max_moved")
DRAFT_FIELDS = frozenset((*SCALARS, "visual_refs", "uncertainties"))
_QUOTE_FIELDS = {"value", "quote", "turn"}
_VIEW_FIELDS = {"end", "face", "key_orientation", "position_from_left"}
_NUM = r"[0-9]{1,9}(?![0-9])|[零一二两三四五六七八九十]"
_BOARD = r"(?:子板\s*)?(?:sub)?(B[0-9]+)(?![A-Za-z0-9_-])"
_TARGET_BOARD_ALIASES = {alias: board for board in BOARDS[1:] for alias in (board, board.removeprefix("sub"))}
_LOCK = r"锁(?:住|定)?\s*([AB])\s*端\s*"
_HOLES = rf"((?:{_NUM})(?:\s*(?:号|孔)?\s*[、和与及,，]\s*(?:{_NUM}))*)\s*(?:号\s*)?(?:物理\s*)?(?:孔|针|端子)?"
_VIEW_PREFIX = r"(?:(B4B-XH-A|XHP-4)\s*)?(?:从|以)?(?:板端)?安装面(?:看|观察)?[\s,，：:]*防呆凸台朝右[\s,，]*"
_POSITIONS = rf"(?:左起|从左数)\s*第?\s*({_NUM})\s*(?:孔|位|个孔)"
_ONLY = r"(?:只准|只允许|仅允许|仅可|只可|只能|仅|只)"
_RULES = tuple((kind, re.compile(pattern, re.IGNORECASE)) for kind, pattern in (
    ("correction", r"(?:请)?将上一条锁孔按物理孔号更正为\s*([AB])\s*端\s*" + _HOLES),
    ("physical", r"(?:请)?按物理孔号\s*" + _LOCK + _HOLES),
    ("harness_id", r"(?:库存线束\s*)?(H[0-9]+)\s*这(?:根|条)(?:线束|线)?\s*(?:先\s*)?"
     r"(?:拿[来去]|用来)\s*试装(?=\s*(?:[。.!！；;，,\r\n]|$))"),
    ("harness_id", r"(?:请)?(?:使用|采用|选择|用|库存线束|线束[：:]?)\s*(?:库存线束\s*|线束\s*)?(H[0-9]+)(?![A-Za-z0-9_-])"),
    ("required_boards", r"(?:同一根线束\s*)?(?:要求|必须|须)?\s*同时\s*(?:连接|接|兼容|适配|支持|用于)\s*" + _BOARD
     + r"\s*(?:以及|和|与|及|[/、，,])\s*" + _BOARD),
    ("required_boards", r"(?:(?:只需|仅需|只能|只|仅)\s*)?(?:连接|接|兼容|适配)\s*" + _BOARD),
    ("fixed", r"(?:禁止|不允许|不准|不得|不许|不能|不)\s*(?:任何\s*)?(?:改针|换针|改线|退针(?:重插)?|移动(?:任意)?端子)|禁改"),
    ("movable_ends", _ONLY + r"\s*(?:移动|动)\s*([AB])\s*端(?:改针)?"),
    ("movable_ends", _ONLY + r"\s*([AB])\s*端\s*(?:改针|退针(?:重插)?|移动端子)"),
    ("visual_refs", _LOCK + _VIEW_PREFIX + _POSITIONS),
    ("view_pending", _LOCK + rf"(?:最[左右](?:边)?\s*(?:孔|位)|{_POSITIONS})"),
    ("locks", _LOCK + _HOLES),
    ("max_moved", rf"(?:最多|至多)\s*(?:移动|动|改动)\s*({_NUM})\s*个?\s*(?:端子|针)"),
))
_SEPARATORS = re.compile(r"[\s。.!！?？；;，,]+")
_BOUNDARY = re.compile(r"[。.!！?？；;，,\r\n]")
_CN_NUMBERS = dict(zip("零一二三四五六七八九十两", (*range(11), 2)))


@dataclass(frozen=True)
class _Claim:
    value: object
    turn: int
    start: int
    end: int


def _number(value):
    return _CN_NUMBERS[value] if value in _CN_NUMBERS else int(value)


def _match_value(kind, match):
    parts = match.groups()
    if kind == "fixed":
        return []
    if kind == "required_boards":
        return sorted("sub" + name.upper() for name in parts)
    if kind in ("locks", "physical", "correction"):
        end, holes = parts
        return [{"end": end.upper(), "cavities": sorted(_number(n) for n in re.findall(_NUM, holes))}]
    if kind == "visual_refs":
        end, part, position = parts
        result = {"end": end.upper(), "face": "mounting_surface", "key_orientation": "boss_right",
                  "position_from_left": _number(position)}
        if part is not None:
            result["part_number"] = part.upper()
        return result
    if kind == "max_moved":
        return _number(parts[0])
    if kind == "movable_ends":
        return [parts[0].upper()]
    return parts[0].upper()


def _claims(text, turn):
    cursor = 0
    while cursor < len(text):
        sep = _SEPARATORS.match(text, cursor)
        if sep:
            cursor = sep.end()
            continue
        for kind, pattern in _RULES:
            match = pattern.match(text, cursor)
            if match:
                end = cursor + len(match[0].rstrip())
                yield "movable_ends" if kind == "fixed" else kind, _Claim(_match_value(kind, match), turn, cursor, end)
                cursor = match.end()
                break
        else:
            boundary = _BOUNDARY.search(text, cursor)
            end = boundary.start() if boundary else len(text)
            yield "order", _Claim(None, turn, cursor, end)
            cursor = end


def _quoted(claim, turns):
    text = turns[claim.turn - 1]
    quote = text[claim.start:claim.end].strip()
    if text.find(quote, text.find(quote) + 1) != -1:
        quote = text.strip()
    return {"value": claim.value, "quote": quote, "turn": claim.turn}


def _merge_locks(old, new):
    if old.turn != new.turn:
        return old if old.value == new.value else None
    cavities = {}
    for row in (*old.value, *new.value):
        cavities.setdefault(row["end"], set()).update(row["cavities"])
    locks = [{"end": end, "cavities": sorted(pins)} for end, pins in sorted(cavities.items())]
    return _Claim(locks, old.turn, min(old.start, new.start), max(old.end, new.end))


def _collect(turns):
    scalars, visual, pending, issues = {}, [], [], []
    for turn, text in enumerate(turns, 1):
        for field, claim in _claims(text, turn):
            if field == "order":
                issues.append(("ORDER_UNRESOLVED", field, claim, "请明确尚未识别的要求，并拆成独立句。"))
                continue
            if field == "view_pending":
                pending.append(claim)
                continue
            if field == "visual_refs":
                visual.append(claim)
                continue
            if field in ("physical", "correction"):
                match = (len(pending) == 1 and pending[0].turn == turn - 1
                         and pending[0].value == claim.value[0]["end"])
                if match:
                    pending.clear()
                elif field == "correction":
                    issues.append(("ORDER_CONFLICT", "locks", claim, "请明确要更正的上一轮同端别锁孔。"))
                    continue
                field = "locks"
            old = scalars.get(field)
            if old is None or old.value == claim.value:
                scalars[field] = claim
                continue
            merged = _merge_locks(old, claim) if field == "locks" else None
            if merged is not None:
                scalars[field] = merged
                continue
            issues.append(("ORDER_CONFLICT", field, claim, "要求与前述工单冲突，请明确撤销哪条约束。"))
    issues.extend(("VIEW_UNRESOLVED", "locks", claim, "请给出物理孔号，或提供观察面和防呆特征朝向。")
                  for claim in pending)
    return scalars, visual, issues


def _turns(turns):
    require(isinstance(turns, list) and turns and all(isinstance(text, str) and text.strip() for text in turns),
            "ORDER_SCHEMA", "order#turns", "需要依次提供非空工单和补料原文")


def extract_rules(turns: list[str]) -> dict:
    """Produce the same quoted draft shape used by model adapters."""
    _turns(turns)
    scalars, visual, issues = _collect(turns)
    draft = {key: _quoted(scalars[key], turns) if key in scalars else None for key in SCALARS}
    draft["visual_refs"] = [_quoted(claim, turns) for claim in visual]
    draft["uncertainties"] = []
    for _, field, claim, _ in issues:
        quoted = _quoted(claim, turns)
        draft["uncertainties"].append({"field": field, "quote": quoted["quote"], "turn": quoted["turn"]})
    return draft


def _quote_range(reference, turns, path, keys=_QUOTE_FIELDS):
    require(isinstance(reference, dict) and reference.keys() == keys,
            "DRAFT_SCHEMA", path, "字段需要明确的值、原话和轮次")
    turn, quote = reference["turn"], reference["quote"]
    require(type(turn) is int and 1 <= turn <= len(turns) and isinstance(quote, str) and quote.strip(),
            "DRAFT_QUOTE", path, "需要可定位的原话和有效的 1 起始轮次")
    text = turns[turn - 1]
    start = text.find(quote)
    require(start >= 0 and text.find(quote, start + 1) == -1,
            "DRAFT_QUOTE", path, "原话必须在指定轮次恰好出现一次，请补充上下文以定位")
    return turn, start, start + len(quote)


def _normalized(field, value, path):
    if field == "harness_id":
        require(isinstance(value, str) and value in INVENTORY,
                "UNKNOWN_INVENTORY", path, "请使用受控库存 H01 或 H02")
    elif field == "required_boards":
        require(isinstance(value, list) and value and all(
            isinstance(name, str) and name in _TARGET_BOARD_ALIASES for name in value
        ), "TARGET_BOARDS", path, "需要明确的子板版本")
        boards = [_TARGET_BOARD_ALIASES[name] for name in value]
        require(len(set(boards)) == len(boards), "TARGET_BOARDS", path, "子板版本重复，包含别名重复")
        return sorted(boards)
    elif field == "movable_ends":
        require(value in ([], ["B"]), "MOVE_SCOPE", path, "请明确禁止改针或只允许动 B 端")
    elif field == "max_moved":
        require(type(value) is int and value >= 0, "MOVE_LIMIT", path, "移动上限需要非负整数")
    elif field == "locks":
        require(isinstance(value, list), "LOCK_CAVITY", path, "锁孔需要按端别声明")
        locks = {}
        for lock in value:
            require(isinstance(lock, dict) and lock.keys() == {"end", "cavities"} and lock["end"] in ("A", "B")
                    and isinstance(lock["cavities"], list) and lock["cavities"]
                    and all(type(c) is int and c in CAVITIES for c in lock["cavities"]),
                    "LOCK_CAVITY", path, "需要明确端别及 1–4 的整数物理孔号")
            locks.setdefault(lock["end"], set()).update(lock["cavities"])
        return [{"end": end, "cavities": sorted(cavities)} for end, cavities in sorted(locks.items())]
    else:
        require(isinstance(value, dict) and _VIEW_FIELDS <= value.keys() <= _VIEW_FIELDS | {"part_number"}
                and value["end"] in ("A", "B") and type(value["position_from_left"]) is int
                and value["position_from_left"] in CAVITIES and value["face"] == "mounting_surface"
                and value["key_orientation"] == "boss_right" and value.get("part_number", HEADER) == HEADER,
                "VIEW_UNRESOLVED", path, "请给出物理孔号，或提供已核验的料号、观察面和防呆特征朝向")
        return {**value, "part_number": HEADER}
    return value


def _check_claim(field, reference, observed, turns, path):
    turn, start, end = _quote_range(reference, turns, path)
    value = _normalized(field, reference["value"], path)
    require(observed is not None and value == _normalized(field, observed.value, path),
            "DRAFT_CONFLICT", path, "草稿的值与可核对的原文要求不符")
    require(turn == observed.turn and start <= observed.start and end >= observed.end,
            "DRAFT_QUOTE", path, "请引用明确声明该字段的完整原话及其轮次")
    return value


def _blocking_issue(issues, turns):
    if issues:
        code, field, claim, help_text = issues[0]
        quoted = _quoted(claim, turns)
        raise ConfirmationRequired(code, f"order#turns[{claim.turn}].{field}", f"{quoted['quote']!r}。{help_text}")


def check_draft(draft: dict, turns: list[str]) -> dict:
    """Convert a grounded draft into the existing deterministic solver input."""
    _turns(turns)
    require(isinstance(draft, dict) and draft.keys() == DRAFT_FIELDS and isinstance(draft["visual_refs"], list)
            and isinstance(draft["uncertainties"], list), "DRAFT_SCHEMA", "draft", "草稿字段不完整或含额外字段")
    scalars, visual, issues = _collect(turns)
    for i, ref in enumerate(draft["uncertainties"]):
        path = f"draft#uncertainties[{i}]"
        turn, start, end = _quote_range(ref, turns, path, {"field", "quote", "turn"})
        field = ref["field"]
        require(isinstance(field, str) and field in (*SCALARS, "visual_refs", "order"),
                "DRAFT_SCHEMA", path, "不确定项需要定位到允许的字段")
        issues.append(("DRAFT_UNCERTAIN", field, _Claim(None, turn, start, end), "请确认这项要求。"))
    _blocking_issue(issues, turns)

    defaults = {"locks": [], "max_moved": None}
    missing = {"harness_id": "UNKNOWN_INVENTORY", "required_boards": "TARGET_BOARDS", "movable_ends": "MOVE_SCOPE"}
    result = {}
    for name in SCALARS:
        ref, observed = draft[name], scalars.get(name)
        path = f"draft#{name}"
        if ref is None:
            require(observed is None, "DRAFT_OMISSION", path, "原文已声明此项，请在草稿中保留")
            require(name in defaults, missing.get(name), path, "原文缺少必需的明确声明")
            result[name] = defaults[name]
        else:
            result[name] = _check_claim(name, ref, observed, turns, path)
    require(len(draft["visual_refs"]) == len(visual), "DRAFT_CONFLICT", "draft#visual_refs", "草稿与原文的观察位置数量不符")
    result["visual_refs"] = [_check_claim("visual_refs", ref, observed, turns, f"draft#visual_refs[{i}]")
                             for i, (ref, observed) in enumerate(zip(draft["visual_refs"], visual))]
    return result
