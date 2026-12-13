"""Workspace-driven deterministic rule extractor for V2 natural-language work orders."""

from __future__ import annotations

import re
from typing import Any

from ..contracts import WorkspaceEvidenceV2
from .end_resolver import (
    infer_default_target_ends,
    infer_host_end_id,
    infer_target_end_id,
    resolve_end_alias,
    workspace_end_ids,
)
from .lexical_guard import (
    is_clear_single_end_movable_quote,
    span_hits_question,
)
from .vocabulary import empty_draft_v2, extract_vocabulary

_CN_NUMS = {"零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}
_NUM_PAT = r"(?:[0-9]{1,4}(?![0-9])|[零一二两三四五六七八九十])"
_CAV_PAT = r"(?:[A-Za-z][0-9]{1,3}|[0-9]{1,3}|[零一二两三四五六七八九十])"
_CAV_LIST = rf"((?:{_CAV_PAT})(?:\s*(?:号|孔|针|脚)?\s*[、和与及,，]\s*(?:{_CAV_PAT}))*)\s*(?:号\s*)?(?:物理\s*)?(?:孔|针|端子|脚)?"
_END_PAT = r"([A-Za-z][A-Za-z0-9_-]{0,7})"
_ONLY_PAT = r"(?:只准|只允许|仅允许|仅可|只可|只能|仅|只)"
_FACE_MAP = {
    "安装面": "mounting_surface",
    "板端安装面": "mounting_surface",
    "焊接面": "solder_side",
    "背面": "solder_side",
    "插合面": "mating_face",
    "对接面": "mating_face",
    "线侧": "wire_side",
    "进线面": "wire_side",
    "压接面": "wire_side",
}
_ORIENT_MAP = {
    "防呆凸台朝右": "boss_right",
    "凸台朝右": "boss_right",
    "防呆朝右": "boss_right",
    "防呆凸台朝左": "boss_left",
    "凸台朝左": "boss_left",
    "防呆朝左": "boss_left",
    "防呆凸台朝上": "boss_up",
    "防呆朝上": "boss_up",
    "防呆凸台朝下": "boss_down",
    "防呆朝下": "boss_down",
}

_FILLER_PAT = re.compile(
    r"^(?:请|麻烦|帮忙|另外|还有|并且|以及|然后|顺便|先|再|这里|这边|本次|当前|工单|要求|需要|希望|一下|即可|谢谢|好的|收到|老大让我|把|将|这根|这条|那根|那条|线束|库存里|给我|帮我|按要求|确认一下|呢|吧|啊|呀|的|了|都|也|就|要|\s|[。.!！；;，,：:、()（）【】\[\]\"'“”‘’])+$"
)
_BOUNDARY_RE = re.compile(r"[。.!！?？；;，,\r\n]")
_SEP_RE = re.compile(r"[\s。.!！；;，,\r\n]+")


def _parse_int_token(token: str) -> int:
    t = token.strip()
    if t in _CN_NUMS:
        return _CN_NUMS[t]
    return int(t)


def _parse_cavities(raw: str) -> list[str]:
    tokens = re.findall(_CAV_PAT, raw)
    result: list[str] = []
    for tok in tokens:
        if tok in _CN_NUMS:
            val = str(_CN_NUMS[tok])
        elif tok.isdigit():
            val = str(int(tok))
        else:
            val = tok.upper()
        if val not in result:
            result.append(val)
    return result


def _unique_quote(text: str, start: int, end: int) -> str:
    quote = text[start:end].strip()
    if quote and text.find(quote, text.find(quote) + 1) != -1:
        return text.strip()
    return quote


def extract_rules_v2(turns: list[str], workspace: WorkspaceEvidenceV2) -> dict[str, Any]:
    """Workspace-driven fast rule extractor (supports V1 & V2 syntax, right-edge views, patches)."""
    vocab = extract_vocabulary(workspace)
    draft = empty_draft_v2()

    ws_ends = workspace_end_ids(workspace)
    default_host_end = infer_host_end_id(workspace)
    default_target_ends = infer_default_target_ends(workspace, host_end_id=default_host_end)
    cn_end_tokens = (
        "主板端", "主机端", "主板侧", "主机侧", "主控端", "母板端",
        "子板端", "从板端", "目标端", "子板侧", "目标侧",
    )
    ws_end_alts = "|".join(re.escape(e) for e in sorted(ws_ends, key=len, reverse=True))
    end_id_token = (
        rf"(?:(?:{ws_end_alts}|[A-Za-z][A-Za-z0-9_-]{{0,15}})\s*端(?!子)|"
        + "|".join(re.escape(t) for t in sorted(cn_end_tokens, key=len, reverse=True))
        + ")"
    )
    excl_end_target = rf"(?:{end_id_token}|另一端|另外一端|其余端|其他端|其它端)"
    excl_verb = r"(?:移动|动针|改动|改针|换针|改线|退针(?:重插)?|重插|动|改|调整|碰)"
    excl_neg = r"(?:不要|别|不得|不许|不能|不允许|不准|禁止|切勿|勿|不可)"
    no_cav_trail = r"(?!\s*(?:的\s*)?(?:第?\s*[0-9一二两三四五六七八九十A-Za-z]{1,4}\s*(?:号|物理)?\s*(?:孔|针|脚|端子|位)|(?:最[左右]|[左右]起|从[左右]数)))"
    excl_clause = (
        rf"(?:(?:(?:还是|仍然|依然)?\s*{excl_neg}\s*(?:去|再)?\s*(?:{excl_verb}\s*(?:任何)?\s*{excl_end_target}|"
        rf"(?:在|对|把|将)\s*{excl_end_target}\s*(?:上)?\s*{excl_verb}))|"
        rf"(?:{excl_end_target}\s*(?:这边|方面)?\s*(?:还是|仍然|依然){{0,2}}\s*(?:保持\s*不动|保持\s*不改|保持\s*原样|(?:保持\s*)?(?:{excl_neg}|不)\s*(?:去|再)?\s*{excl_verb}))){no_cav_trail}"
    )
    harness_tokens = sorted(vocab.harnesses, key=len, reverse=True)
    harness_pat = (
        "(?:" + "|".join(re.escape(h) for h in harness_tokens) + r"|H[0-9]+)(?![A-Za-z0-9_-])"
        if harness_tokens
        else r"H[0-9]+(?![A-Za-z0-9_-])"
    )

    board_tokens = sorted(vocab.board_aliases.keys(), key=len, reverse=True)
    board_pat = (
        "(?:子板\\s*)?(?:"
        + "|".join(re.escape(tok) for tok in board_tokens)
        + r"|(?:sub)?B[0-9]+)(?![A-Za-z0-9_-])"
    )
    part_pat = (
        "(?:" + "|".join(re.escape(p) for p in sorted(vocab.part_numbers, key=len, reverse=True)) + ")"
        if vocab.part_numbers
        else r"[A-Za-z0-9][A-Za-z0-9_-]{2,}"
    )
    sig_tokens = sorted(
        {
            *vocab.signals,
            "电源", "供电", "地线", "地", "屏蔽",
            "PWR", "GND", "TX", "RX", "UART", "SPI", "I2C", "CAN", "CAN_H", "CAN_L",
            "RS485", "RESET", "BOOT", "SWD", "JTAG", "SHIELD", "CLK", "PWM",
        },
        key=len,
        reverse=True,
    )
    sig_pat = "(?:" + "|".join(re.escape(s) for s in sig_tokens) + ")"

    rules: list[tuple[str, re.Pattern[str]]] = [
        ("op_correct_lock", re.compile(rf"(?:请)?将上一条锁孔按物理孔号更正为\s*({end_id_token})\s*" + _CAV_LIST, re.IGNORECASE)),
        ("op_cancel_lock", re.compile(rf"(?:请)?(?:取消|撤销|解除)\s*(?:锁孔\s*)?({end_id_token})\s*" + _CAV_LIST + r"(?:的?锁(?:定|孔))?", re.IGNORECASE)),
        ("op_relax_moves", re.compile(rf"(?:请)?(?:将|把)?(?:最多|至多)(?:移动|动针|改动)(?:上限)?(?:放宽|改|调整)(?:到|为)\s*({_NUM_PAT})\s*个?\s*(?:端子|针)?")),
        ("op_switch_stock", re.compile(rf"(?:请)?(?:改用|换成|更换为)\s*(?:库存线束\s*|线束\s*)?({harness_pat})", re.IGNORECASE)),
        ("auto_inventory", re.compile(r"(?:请)?(?:自动(?:从库存)?选(?:型|线束)|从全部库存中?择优|允许新做线束)")),
        ("pool_inventory", re.compile(rf"(?:从|在)\s*(?:库存线束\s*)?({harness_pat})\s*(?:和|与|、|,|，|或)\s*({harness_pat})\s*(?:中|里)?(?:择优|选(?:择|型)|挑选)", re.IGNORECASE)),
        ("stock_spoken", re.compile(rf"(?:库存线束\s*)?({harness_pat})\s*这(?:根|条)(?:线束|线)?\s*(?:先\s*)?(?:拿[来去]|用来)\s*试装(?=\s*(?:[。.!！；;，,\r\n]|$))", re.IGNORECASE)),
        ("stock_single", re.compile(rf"(?:(?:这次|本次|这里|这边|目前|最终|最后|仍然|依然)?\s*还是\s*|请)?(?:使用|采用|选择|用|库存线束|线束[：:]?)\s*(?:库存线束\s*|线束\s*)?({harness_pat})", re.IGNORECASE)),
        ("targets_dual", re.compile(r"(?:同一根线束\s*)?(?:要求|必须|须)?\s*同时\s*(?:连接|接|兼容|适配|支持|用于)\s*(" + board_pat + r")\s*(?:以及|和|与|及|[/、，,])\s*(" + board_pat + r")", re.IGNORECASE)),
        ("targets_opt", re.compile(r"(?:可选|尽力)\s*(?:连接|接|兼容|适配)\s*(" + board_pat + r")", re.IGNORECASE)),
        ("targets_single", re.compile(r"(?:(?:只需|仅需|只能|只|仅|我要)\s*)?(?:连接|接|兼容|适配)\s*(" + board_pat + r")", re.IGNORECASE)),
        ("move_excl_pos", re.compile(rf"(?P<excl>{excl_clause})\s*[，,；;]\s*{_ONLY_PAT}\s*(?:(?:移动|动|改)\s*(?P<e1>{end_id_token})(?:改针|退针(?:重插)?)?|(?P<e2>{end_id_token})\s*(?:改针|退针(?:重插)?|移动端子))", re.IGNORECASE)),
        ("move_fixed", re.compile(r"(?:禁止|不允许|不准|不得|不许|不能|不)\s*(?:任何\s*)?(?:改针|换针|改线|退针(?:重插)?|移动(?:任意)?端子)|禁改")),
        ("move_both", re.compile(rf"(?:(?:({end_id_token}|(?:{ws_end_alts}))\s*[和与及]\s*({end_id_token}|(?:{ws_end_alts})))|双端|两端)\s*(?:都|均)?(?:可|允许)(?:以)?(?:改针|移动|动|改|退针(?:重插)?)", re.IGNORECASE)),
        ("move_single_1", re.compile(_ONLY_PAT + rf"\s*(?:移动|动|改)\s*({end_id_token})(?:改针|退针(?:重插)?)?(?:\s*[，,；;]?\s*(?P<excl>{excl_clause}))?", re.IGNORECASE)),
        ("move_single_2", re.compile(_ONLY_PAT + rf"\s*({end_id_token})\s*(?:改针|退针(?:重插)?|移动端子)(?:\s*[，,；;]?\s*(?P<excl>{excl_clause}))?", re.IGNORECASE)),
        ("lock_empty", re.compile(rf"(?:锁(?:住|定)?空孔\s*({end_id_token})\s*" + _CAV_LIST + rf"|({end_id_token})\s*" + _CAV_LIST + r"\s*(?:锁空孔|禁插|保持空孔))", re.IGNORECASE)),
        ("lock_visual_framed", re.compile(
            rf"锁(?:住|定)?\s*({end_id_token})\s*(?:(" + part_pat + r")\s*)?(?:从|以)?(板端安装面|安装面|焊接面|插合面|对接面|线侧|进线面|压接面)(?:看|观察)?[\s,，：:]*(防呆凸台朝[右左上下]|凸台朝[右左上下]|防呆朝[右左上下])[\s,，]*(?:第\s*(" + _NUM_PAT + r")\s*排\s*)?(?:(左起|从左数|右起|从右数)\s*第?\s*(" + _NUM_PAT + r")\s*(?:孔|位|个孔))",
            re.IGNORECASE,
        )),
        ("lock_visual_unframed", re.compile(
            rf"锁(?:住|定)?\s*({end_id_token})\s*(?:(最[左右])(?:边)?\s*(?:孔|位)|(左起|从左数|右起|从右数)\s*第?\s*(" + _NUM_PAT + r")\s*(?:孔|位|个孔))",
            re.IGNORECASE,
        )),
        ("lock_signal", re.compile(r"(?:请)?(?:锁定|锁住|保护)\s*(" + sig_pat + r"(?:\s*[、和与及,，/]\s*" + sig_pat + r")*)\s*(?:信号|线|总线|差分对)", re.IGNORECASE)),
        ("lock_physical", re.compile(rf"(?:请)?(?:按物理孔号\s*)?锁(?:住|定)?\s*({end_id_token})\s*" + _CAV_LIST, re.IGNORECASE)),
        ("max_moved_end", re.compile(rf"({end_id_token})\s*(?:最多|至多)\s*(?:移动|动|改动)\s*({_NUM_PAT})\s*个?\s*(?:端子|针)", re.IGNORECASE)),
        ("max_moved", re.compile(rf"(?:最多|至多)\s*(?:移动|动|改动)\s*({_NUM_PAT})\s*个?\s*(?:端子|针)")),
    ]

    def _norm_end_token(raw: str | None) -> str | None:
        if not raw:
            return None
        return resolve_end_alias(
            raw,
            host_end_id=default_host_end,
            valid_ends=ws_ends,
            target_ends=default_target_ends,
        )

    def _norm_board_token(raw: str) -> str:
        cleaned = re.sub(r"^子板\s*", "", raw.strip())
        resolved = vocab.resolve_board(cleaned)
        if resolved:
            return resolved
        if re.fullmatch(r"B[0-9]+", cleaned, re.IGNORECASE):
            return "sub" + cleaned.upper()
        return cleaned

    def _set_claim(field: str, value: Any, quote: str, turn: int) -> None:
        previous = draft[field]
        if previous is not None and previous["value"] != value:
            draft["uncertainties"].append({
                "field": field, "reason_code": "CONFLICT", "quote": quote, "turn": turn,
                "detail": f"与第 {previous['turn']} 轮“{previous['quote']}”冲突，请明确采用哪一项。",
            })
            return
        draft[field] = {"value": value, "quote": quote, "turn": turn}

    for turn_idx, text in enumerate(turns, 1):
        cursor = 0
        while cursor < len(text):
            sep = _SEP_RE.match(text, cursor)
            if sep:
                cursor = sep.end()
                continue
            matched = False
            for kind, pat in rules:
                m = pat.match(text, cursor)
                if not m:
                    continue
                if kind == "stock_single" and "还是" in m.group(0):
                    if span_hits_question(text, (cursor, m.end())):
                        continue
                resolved_end: str | None = None
                if kind in ("move_single_1", "move_single_2", "move_excl_pos"):
                    raw_end = (m.group("e1") or m.group("e2")) if kind == "move_excl_pos" else m.group(1)
                    resolved_end = _norm_end_token(raw_end)
                    if resolved_end is None:
                        continue
                    if m.group("excl") and not is_clear_single_end_movable_quote(
                        m.group(0), [resolved_end],
                        host_end_id=default_host_end, valid_ends=ws_ends, target_ends=default_target_ends,
                    ):
                        continue
                elif kind in ("max_moved_end", "lock_physical", "lock_visual_framed", "lock_visual_unframed", "op_correct_lock", "op_cancel_lock"):
                    resolved_end = _norm_end_token(m.group(1))
                    if resolved_end is None:
                        continue
                elif kind == "lock_empty":
                    resolved_end = _norm_end_token(m.group(1) or m.group(3))
                    if resolved_end is None:
                        continue
                end = cursor + len(m[0].rstrip())
                quote = _unique_quote(text, cursor, end)
                cursor = m.end()
                matched = True
                if kind == "stock_single" or kind == "stock_spoken":
                    _set_claim("inventory_mode", "specific", quote, turn_idx)
                    _set_claim("candidate_harnesses", [m.group(1).upper()], quote, turn_idx)
                elif kind == "pool_inventory":
                    _set_claim("inventory_mode", "candidate_pool", quote, turn_idx)
                    _set_claim("candidate_harnesses", [m.group(1).upper(), m.group(2).upper()], quote, turn_idx)
                elif kind == "auto_inventory":
                    mode = "new_build_allowed" if "新做" in quote else "auto_select"
                    _set_claim("inventory_mode", mode, quote, turn_idx)
                    _set_claim("candidate_harnesses", list(vocab.harnesses), quote, turn_idx)
                elif kind == "targets_dual":
                    boards = sorted({_norm_board_token(m.group(1)), _norm_board_token(m.group(2))})
                    draft["targets"] = {
                        "value": [
                            {"board_id": b, "connector_ref": None, "end_id": infer_target_end_id(workspace, board_id=b, host_end_id=default_host_end), "requirement": "required", "compat_group": "default"}
                            for b in boards
                        ],
                        "quote": quote,
                        "turn": turn_idx,
                    }
                elif kind in ("targets_single", "targets_opt"):
                    b = _norm_board_token(m.group(1))
                    req = "optional" if kind == "targets_opt" else "required"
                    item = {"board_id": b, "connector_ref": None, "end_id": infer_target_end_id(workspace, board_id=b, host_end_id=default_host_end), "requirement": req, "compat_group": "default"}
                    if draft["targets"] is None:
                        draft["targets"] = {"value": [item], "quote": quote, "turn": turn_idx}
                    else:
                        draft["targets"]["value"].append(item)
                elif kind == "move_fixed":
                    _set_claim("movable_ends", [], quote, turn_idx)
                elif kind == "move_both":
                    e1, e2 = _norm_end_token(m.group(1)), _norm_end_token(m.group(2))
                    both_ends = list(dict.fromkeys([e1, e2])) if (e1 and e2) else list(dict.fromkeys([default_host_end, *default_target_ends]))
                    _set_claim("movable_ends", both_ends, quote, turn_idx)
                elif kind in ("move_single_1", "move_single_2", "move_excl_pos"):
                    assert resolved_end is not None
                    _set_claim("movable_ends", [resolved_end], quote, turn_idx)
                elif kind == "max_moved":
                    _set_claim("max_moved", _parse_int_token(m.group(1)), quote, turn_idx)
                elif kind == "max_moved_end":
                    assert resolved_end is not None
                    draft["max_moved_by_end"].append({"value": {"end_id": resolved_end, "limit": _parse_int_token(m.group(2))}, "quote": quote, "turn": turn_idx})
                elif kind == "lock_physical":
                    assert resolved_end is not None
                    draft["locks"].append({"value": {"kind": "physical", "end_id": resolved_end, "connector_ref": None, "cavities": _parse_cavities(m.group(2))}, "quote": quote, "turn": turn_idx})
                elif kind == "lock_empty":
                    assert resolved_end is not None
                    cavs = _parse_cavities(m.group(2) or m.group(4))
                    draft["locks"].append({"value": {"kind": "empty", "end_id": resolved_end, "connector_ref": None, "cavities": cavs}, "quote": quote, "turn": turn_idx})
                elif kind == "lock_visual_framed":
                    assert resolved_end is not None
                    _, part, face_cn, orient_cn, row_tok, edge_cn, pos_tok = m.groups()
                    edge = "right" if "右" in edge_cn else "left"
                    draft["locks"].append({
                        "value": {
                            "kind": "visual", "end_id": resolved_end, "connector_ref": None,
                            "part_number": part.upper() if part else None, "face": _FACE_MAP[face_cn],
                            "key_orientation": _ORIENT_MAP[orient_cn], "reference_edge": edge,
                            "position": _parse_int_token(pos_tok), "row": _parse_int_token(row_tok) if row_tok else None,
                        },
                        "quote": quote, "turn": turn_idx,
                    })
                elif kind == "lock_visual_unframed":
                    assert resolved_end is not None
                    _, extreme, edge_cn, pos_tok = m.groups()
                    edge = "right" if ("右" in (extreme or edge_cn)) else "left"
                    pos = 1 if extreme else _parse_int_token(pos_tok)
                    draft["locks"].append({
                        "value": {
                            "kind": "visual", "end_id": resolved_end, "connector_ref": None, "part_number": None,
                            "face": None, "key_orientation": None, "reference_edge": edge, "position": pos, "row": None,
                        },
                        "quote": quote, "turn": turn_idx,
                    })
                elif kind == "lock_signal":
                    raw_sigs = re.split(r"[\s、和与及,，/]+", m.group(1).strip())
                    norm_sigs = [
                        "PWR" if s in ("电源", "供电") else ("GND" if s in ("地", "地线") else s.upper())
                        for s in raw_sigs if s
                    ]
                    draft["locks"].append({"value": {"kind": "signal", "signals": sorted(set(norm_sigs)), "nets": []}, "quote": quote, "turn": turn_idx})
                elif kind == "op_correct_lock":
                    assert resolved_end is not None
                    draft["operations"].append({
                        "value": {"op": "resolve_uncertainty", "field": "locks", "value": {"kind": "physical", "end_id": resolved_end, "connector_ref": None, "cavities": _parse_cavities(m.group(2))}, "target_quote": None},
                        "quote": quote, "turn": turn_idx,
                    })
                elif kind == "op_cancel_lock":
                    assert resolved_end is not None
                    draft["operations"].append({
                        "value": {"op": "remove", "field": "locks", "value": {"end_id": resolved_end, "cavities": _parse_cavities(m.group(2))}, "target_quote": None},
                        "quote": quote, "turn": turn_idx,
                    })
                elif kind == "op_relax_moves":
                    draft["operations"].append({
                        "value": {"op": "relax", "field": "max_moved", "value": _parse_int_token(m.group(1)), "target_quote": None},
                        "quote": quote,
                        "turn": turn_idx,
                    })
                elif kind == "op_switch_stock":
                    draft["operations"].append({
                        "value": {"op": "set", "field": "candidate_harnesses", "value": [m.group(1).upper()], "target_quote": None},
                        "quote": quote,
                        "turn": turn_idx,
                    })
                break
            if not matched:
                b = _BOUNDARY_RE.search(text, cursor)
                end = b.start() if b else len(text)
                if end == cursor:
                    cursor += 1
                    continue
                seg = text[cursor:end].strip()
                if seg and not _FILLER_PAT.fullmatch(seg):
                    draft["uncertainties"].append({
                        "field": "locks" if re.search(r"锁|[孔脚]|保持原位|固定", seg) else "order",
                        "reason_code": "UNRECOGNIZED",
                        "quote": _unique_quote(text, cursor, end),
                        "turn": turn_idx,
                        "detail": "规则抽取器未识别该子句",
                    })
                cursor = end
    return draft
