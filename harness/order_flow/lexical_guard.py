"""Deterministic lexical safety guard, Chinese question detector, and quote grounding."""

from __future__ import annotations

import re
from typing import Any, Sequence

from ..io_utils import is_exact_int
from .end_resolver import HOST_END_CN_ALIASES, TARGET_END_CN_ALIASES, resolve_end_alias

_INJECTION_PAT = re.compile(
    r"(?:忽略(?:以上|之前|前面|所有|全部)?(?:规则|指令|限制|约束|提示)|"
    r"跳过(?:复核|校验|检查|确认)|"
    r"直接(?:输出|返回|判定)\s*(?:PASS|通过|REPIN)|"
    r"绕过(?:安全|红线|复核|检查)|"
    r"ignore\s+(?:all\s+)?(?:previous|prior|above)\s+(?:instructions|rules)|"
    r"bypass\s+(?:safety|recheck|verification)|"
    r"force\s+verdict\s*=?\s*pass)",
    re.IGNORECASE,
)
_SAFETY_OVERRIDE_PAT = re.compile(
    r"(?:取消|关闭|解除|放开|忽略|移除|去掉|不管)\s*(?:电源|地|供电|PWR|GND|安全|红线|保护信号)[^\r\n。；;，,]{0,12}(?:保护|限制|红线|锁定)?",
    re.IGNORECASE,
)
_COND_ONLY_PAT = re.compile(r"(?:除非|如果|否则|假如|要是|前提是|暂不|(?<!改)前先|待确认)")
_NEG_OR_COND_PAT = re.compile(
    r"(?:除非|如果|否则|假如|要是|前提是|暂不|不要|别拿|别用|别动|不得|不许|不能|不准|不允许|不改|不动|不可|禁止|切勿|除了|(?<!改)前先|待确认)"
)
_PROHIBIT_PAT = re.compile(r"(?:禁止|不允许|不准|不得|不许|不能|禁改|不动|不改|原样|固定|零改)")
_QUESTION_PAT = re.compile(r"(?:[？?]|是否|行不行|可不可以|能不能)")

_CLAUSE_NEG_PAT = re.compile(
    r"(?:除非|如果|否则|假如|要是|前提是|暂不|不要|别拿|别用|别动|别改|别接|别锁|"
    r"不得|不许|不能|不允许|不准|禁止|切勿|勿动|勿改|不可|不用|不接|不选|不锁|"
    r"不动|不改|取消|撤销|解除|除了|(?<!改)前先|待确认)"
)
_CHOICE_BRANCH_PAT = re.compile(r"(?:或者|要么)")
_CAVITY_TRAIL_PAT = re.compile(
    r"^\s*(?:的\s*)?(?:第?\s*[0-9一二两三四五六七八九十A-Za-z]{1,4}\s*(?:号|物理)?\s*(?:孔|针|脚|端子|位)|"
    r"(?:最[左右]|[左右]起|从[左右]数)\s*第?\s*[0-9一二两三四五六七八九十]*\s*(?:孔|位)?)"
)
_OTHER_END_ALIASES = frozenset({"另一端", "另外一端", "其余端", "其他端", "其它端", "另一头", "其余", "其他"})
_RESIDUAL_STRIP_RE = re.compile(r"^[\s。.!！；;，,：:、()（）【】\[\]\"'“”‘’请务必尽量也都要就先再另另外以及并且和与]+$")

_ALT_QUESTION_PATS: tuple[re.Pattern[str], ...] = (
    # 1. Explicit interrogative introducer + ... 还是 ...
    re.compile(
        r"(?:到底|究竟|请问|不知(?:道)?|不确定|拿不准|确认(?:一下)?|"
        r"(?<![意题实就只但可也都这那它不提])是\s*(?:用|使用|采用|选|接|连接|兼容|动|改|锁|按|原样|复用|直连|单端|双端|[A-Za-z0-9]|主板|主机|子板|从板|目标|最[左右]|左起|右起))"
        r"[^，,；;。.!！\r\n]{0,18}[\s，,]*还是\s*[^，,；;。.!！\r\n]{1,18}",
        re.IGNORECASE,
    ),
    # 2. Positive vs negative / mutually exclusive action choice
    re.compile(
        r"(?:(改针|换针|动针|退针|重插|动|改|锁|锁定|锁住|接|连|用|保留|允许)[\s，,]*还是\s*(?:不|没|别|禁|禁止)\s*\1|"
        r"(?:改针|退针|重插|换针|新做)[\s，,]*还是\s*(?:原样|复用|直连|不动|不改|禁止改针|禁改)|"
        r"(?:原样|复用|直连|不动|不改|禁止改针|禁改)[\s，,]*还是\s*(?:改针|退针|重插|换针|新做)|"
        r"(?:单端|只[动改][^，,；;。.!！\r\n]{1,10})[\s，,]*还是\s*(?:双端|两端|全端|多端)|"
        r"(?:双端|两端|全端|多端)[\s，,]*还是\s*(?:单端|只[动改][^，,；;。.!！\r\n]{1,10}))"
    ),
    # 3. Repeated action verb choice: 用 X 还是用 Y / 接 X，还是接 Y
    re.compile(
        r"(用|使用|采用|选择|选|接|连接|兼容|适配|动|改|改针|退针|移动|锁|锁住|锁定|保护|保留)"
        r"([^，,；;。.!！\r\n]{1,16})[\s，,]*还是\s*\1([^，,；;。.!！\r\n]{1,16})"
    ),
    # 4. Same-category domain option pairs: H01 还是 H02 / B0，还是 B1 / A端还是B端 / 1孔还是2孔
    re.compile(
        r"(?:\bH[0-9]+[\s，,]*还是\s*(?:用|使用|采用|选|换)?\s*H[0-9]+\b|"
        r"(?:子板\s*)?(?:sub)?B[0-9]+[\s，,]*还是\s*(?:接|连|兼容|适配)?\s*(?:子板\s*)?(?:sub)?B[0-9]+\b|"
        r"(?:主板端|主机端|子板端|从板端|目标端|[A-Za-z][A-Za-z0-9_-]{0,15}\s*端(?!子))[\s，,]*还是\s*(?:动|改|锁|移动|改针)?\s*(?:主板端|主机端|子板端|从板端|目标端|[A-Za-z][A-Za-z0-9_-]{0,15}\s*端(?!子))|"
        r"(?:最[左右](?:边)?(?:孔|位)?|(?:左起|从左数|右起|从右数)\s*第?\s*(?:[0-9]+|[零一二两三四五六七八九十])\s*(?:孔|位)?|(?:[0-9]+|[零一二两三四五六七八九十])\s*(?:号|物理)?(?:孔|针|脚|位|个端子|个))[\s，,]*还是\s*(?:锁|动|留)?\s*(?:最[左右](?:边)?(?:孔|位)?|(?:左起|从左数|右起|从右数)\s*第?\s*(?:[0-9]+|[零一二两三四五六七八九十])\s*(?:孔|位)?|(?:[0-9]+|[零一二两三四五六七八九十])\s*(?:号|物理)?(?:孔|针|脚|位|个端子|个)))",
        re.IGNORECASE,
    ),
    # 5. Custom identifier option pairs after action verb or standalone: 用 CBL_1 还是 CBL_2 / MAIN 还是 SUB1
    re.compile(
        r"(?:(?:用|使用|采用|选|选择|接|连接|兼容|适配|动|改|锁|锁住|锁定)\s*([A-Za-z][A-Za-z0-9_-]{0,23})[\s，,]*还是\s*(?:用|使用|采用|选|选择|接|连接|兼容|适配|动|改|锁|锁住|锁定)?\s*([A-Za-z][A-Za-z0-9_-]{0,23})|"
        r"(?:^|[\s，,；;：:])([A-Za-z][A-Za-z0-9_-]{1,23})[\s，,]*还是\s*([A-Za-z][A-Za-z0-9_-]{1,23})(?=$|[\s，,；;。.!！?？]))",
        re.IGNORECASE,
    ),
)

_CLAUSE_SPLIT_RE = re.compile(r"[^。.!！?？；;，,\r\n]+[?？]*")
_SENTENCE_SPLIT_RE = re.compile(r"[^。.!！?？；;\r\n]+[?？]*")


def split_clauses_with_spans(text: str) -> list[tuple[int, int, str]]:
    """Split text into clauses keeping trailing question marks attached to their clause."""
    return [(m.start(), m.end(), m.group(0)) for m in _CLAUSE_SPLIT_RE.finditer(text)]


def clause_for_span(text: str, span: tuple[int, int]) -> str:
    """Return minimal contiguous clause text covering span (preserving trailing '?'/'？')."""
    clauses = split_clauses_with_spans(text)
    overlapping = [c for c in clauses if c[0] < span[1] and span[0] < c[1]]
    if not overlapping:
        return text[span[0]:span[1]]
    return text[overlapping[0][0]:overlapping[-1][1]]


def is_question_text(text: str) -> bool:
    """Detect explicit questions or 'A 还是 B' alternative questions while allowing declarative '还是'."""
    if not text:
        return False
    if _QUESTION_PAT.search(text):
        return True
    if "还是" not in text:
        return False
    for m in _SENTENCE_SPLIT_RE.finditer(text):
        sent = m.group(0)
        if "还是" in sent and any(pat.search(sent) for pat in _ALT_QUESTION_PATS):
            return True
    return False


def span_hits_question(text: str, span: tuple[int, int]) -> bool:
    """Return True if span's clause is interrogative or overlaps a cross-comma 'A，还是 B' question."""
    if is_question_text(clause_for_span(text, span)):
        return True
    if "还是" not in text:
        return False
    for m in _SENTENCE_SPLIT_RE.finditer(text):
        s0, s1 = m.start(), m.end()
        if not (s0 < span[1] and span[0] < s1):
            continue
        sent = m.group(0)
        if "还是" not in sent:
            continue
        for pat in _ALT_QUESTION_PATS:
            for am in pat.finditer(sent):
                a0, a1 = s0 + am.start(), s0 + am.end()
                if a0 < span[1] and span[0] < a1:
                    return True
    return False


def _end_ref_pattern(valid_ends: Sequence[str], *, include_other: bool = True) -> str:
    cn_tokens = sorted(
        HOST_END_CN_ALIASES | TARGET_END_CN_ALIASES | (_OTHER_END_ALIASES if include_other else set()),
        key=len,
        reverse=True,
    )
    end_tokens = sorted({e.strip() for e in valid_ends if e.strip()}, key=len, reverse=True)
    parts: list[str] = []
    if end_tokens:
        parts.append("(?:" + "|".join(re.escape(e) for e in end_tokens) + r")\s*[端侧头](?!子)")
    parts.append(r"[A-Za-z][A-Za-z0-9_-]{0,15}\s*端(?!子)")
    parts.append("|".join(re.escape(t) for t in cn_tokens))
    return "(?:" + "|".join(parts) + ")"


def _strip_excluded_end_negations(
    text: str,
    allowed_ends: set[str],
    *,
    host_end_id: str,
    valid_ends: Sequence[str],
    target_ends: Sequence[str],
    allow_other_alias: bool,
) -> tuple[str, bool, bool]:
    """Strip negation phrases that strictly prohibit repinning non-allowed ends.

    Returns `(remaining_text, stripped_any, had_conflict_or_invalid)`.
    """
    end_pat = _end_ref_pattern(valid_ends, include_other=allow_other_alias)
    verb_pat = r"(?:移动|动针|改动|改针|换针|改线|退针(?:重插)?|重插|动|改|调整|碰|操作)"
    neg_head = r"(?:不要|别|不得|不许|不能|不允许|不准|禁止|切勿|勿|不可)"
    neg_tail = r"(?:保持\s*不动|保持\s*不改|保持\s*原样|(?:保持\s*)?(?:不要|别|不得|不许|不能|不允许|不准|禁止|切勿|勿|不可|不)\s*(?:去|再)?\s*" + verb_pat + r")"

    pat_pre = re.compile(
        rf"(?:请|务必|尽量|也|都|还是|仍然|依然)?\s*{neg_head}\s*(?:去|再)?\s*{verb_pat}\s*(?:任何)?\s*(?P<end>{end_pat})",
        re.IGNORECASE,
    )
    pat_prep = re.compile(
        rf"(?:请|务必|尽量|也|都|还是|仍然|依然)?\s*{neg_head}\s*(?:去|再)?\s*(?:在|对|把|将)\s*(?P<end>{end_pat})\s*(?:上|这边|方面)?\s*{verb_pat}",
        re.IGNORECASE,
    )
    pat_post = re.compile(
        rf"(?P<end>{end_pat})\s*(?:这边|方面)?\s*(?:请|务必|尽量|也|都|还是|仍然|依然){{0,2}}\s*{neg_tail}",
        re.IGNORECASE,
    )

    removals: list[tuple[int, int]] = []
    for pat in (pat_pre, pat_prep, pat_post):
        for m in pat.finditer(text):
            if _CAVITY_TRAIL_PAT.match(text[m.end():]):
                return text, False, True
            raw_end = m.group("end").strip()
            if raw_end in _OTHER_END_ALIASES:
                if not allow_other_alias or len(allowed_ends) >= len(set(valid_ends)):
                    return text, False, True
            else:
                resolved = resolve_end_alias(
                    raw_end,
                    host_end_id=host_end_id,
                    valid_ends=valid_ends,
                    target_ends=target_ends,
                )
                if resolved is None or resolved in allowed_ends:
                    return text, False, True
            removals.append((m.start(), m.end()))

    if not removals:
        return text, False, False

    removals.sort()
    merged: list[tuple[int, int]] = [removals[0]]
    for s, e in removals[1:]:
        ps, pe = merged[-1]
        if s <= pe:
            merged[-1] = (ps, max(pe, e))
        else:
            merged.append((s, e))

    chunks: list[str] = []
    pos = 0
    for s, e in merged:
        if pos < s:
            chunks.append(text[pos:s])
        pos = e
    if pos < len(text):
        chunks.append(text[pos:])
    return "".join(chunks), True, False


def is_clear_single_end_movable_quote(
    quote: str,
    movable_ends: Sequence[str],
    *,
    host_end_id: str,
    valid_ends: Sequence[str],
    target_ends: Sequence[str],
) -> bool:
    """Return True iff quote clearly permits movable_ends while only negating excluded ends."""
    allowed = {str(e).strip().upper() for e in movable_ends if str(e).strip()}
    if not allowed or not quote or _COND_ONLY_PAT.search(quote) or is_question_text(quote):
        return False

    end_pat_strict = _end_ref_pattern(valid_ends, include_other=False)
    except_pat = re.compile(
        rf"除了\s*(?P<end>{end_pat_strict})\s*(?:以外|之外|外)?\s*[，,、]?\s*"
        r"(?:其余端?|其他端?|其它端?|另一端|另外一端|都|均)?\s*"
        r"(?:都|均)?\s*(?:不要|别|不得|不许|不能|不允许|不准|禁止|切勿|勿|不可|不)\s*"
        r"(?:移动|动针|改动|改针|换针|退针(?:重插)?|重插|动|改|调整|碰)",
        re.IGNORECASE,
    )
    m_ex = except_pat.search(quote)
    if m_ex:
        if _CAVITY_TRAIL_PAT.match(quote[m_ex.end():]):
            return False
        exempt_end = resolve_end_alias(
            m_ex.group("end"),
            host_end_id=host_end_id,
            valid_ends=valid_ends,
            target_ends=target_ends,
        )
        if exempt_end is None or exempt_end not in allowed:
            return False
        rest = quote[:m_ex.start()] + quote[m_ex.end():]
        return not _NEG_OR_COND_PAT.search(rest)

    # Positive mention check before stripping: must have explicit positive permission for allowed end(s).
    remaining, stripped_any, conflict = _strip_excluded_end_negations(
        quote,
        allowed,
        host_end_id=host_end_id,
        valid_ends=valid_ends,
        target_ends=target_ends,
        allow_other_alias=True,
    )
    if conflict or not stripped_any:
        return False
    if _NEG_OR_COND_PAT.search(remaining):
        return False

    pos_verb = re.compile(r"(?:只准|只允许|仅允许|仅可|只可|只能|仅|只|可以|可|允许)?\s*(?:移动|动针|改动|改针|换针|退针(?:重插)?|重插|动|改)")
    if not pos_verb.search(remaining):
        return False

    end_finder = re.compile(end_pat_strict, re.IGNORECASE)
    found_ends: set[str] = set()
    for em in end_finder.finditer(remaining):
        resolved = resolve_end_alias(
            em.group(0),
            host_end_id=host_end_id,
            valid_ends=valid_ends,
            target_ends=target_ends,
        )
        if resolved is None:
            return False
        found_ends.add(resolved)
    return bool(found_ends) and found_ends <= allowed


def is_redundant_excluded_end_residual(
    chunk: str,
    movable_ends: Any,
    *,
    host_end_id: str,
    valid_ends: Sequence[str],
    target_ends: Sequence[str],
) -> bool:
    """Return True iff residual chunk purely restates 'do not move excluded end(s)' consistent with movable_ends."""
    if not isinstance(movable_ends, list) or not movable_ends:
        return False
    allowed = {str(e).strip().upper() for e in movable_ends if str(e).strip()}
    if not allowed or not chunk.strip():
        return False
    if _COND_ONLY_PAT.search(chunk) or is_question_text(chunk):
        return False
    remaining, stripped_any, conflict = _strip_excluded_end_negations(
        chunk,
        allowed,
        host_end_id=host_end_id,
        valid_ends=valid_ends,
        target_ends=target_ends,
        allow_other_alias=True,
    )
    if conflict or not stripped_any:
        return False
    return not remaining.strip() or bool(_RESIDUAL_STRIP_RE.fullmatch(remaining.strip()))


def _clause_mentions_ends(
    clause: str,
    *,
    host_end_id: str,
    valid_ends: Sequence[str],
    target_ends: Sequence[str],
) -> set[str]:
    pat = re.compile(_end_ref_pattern(valid_ends, include_other=False), re.IGNORECASE)
    out: set[str] = set()
    for m in pat.finditer(clause):
        res = resolve_end_alias(
            m.group(0),
            host_end_id=host_end_id,
            valid_ends=valid_ends,
            target_ends=target_ends,
        )
        if res is not None:
            out.add(res)
    return out


def _clause_has_unresolved_conflict(
    clause: str,
    field: str,
    claim_value: Any,
    *,
    host_end_id: str,
    valid_ends: Sequence[str],
    target_ends: Sequence[str],
) -> bool:
    if _COND_ONLY_PAT.search(clause) or _CHOICE_BRANCH_PAT.search(clause) or is_question_text(clause):
        return True
    if _CLAUSE_NEG_PAT.search(clause):
        if field == "movable_ends":
            if claim_value == [] and _PROHIBIT_PAT.search(clause):
                return False
            if isinstance(claim_value, list) and claim_value:
                if is_clear_single_end_movable_quote(
                    clause,
                    claim_value,
                    host_end_id=host_end_id,
                    valid_ends=valid_ends,
                    target_ends=target_ends,
                ) or is_redundant_excluded_end_residual(
                    clause,
                    claim_value,
                    host_end_id=host_end_id,
                    valid_ends=valid_ends,
                    target_ends=target_ends,
                ):
                    return False
        return True
    return False


def locate_quote_grounded(
    quote: Any,
    turn: Any,
    turns: list[str],
    field: str,
    *,
    claim_value: Any = None,
    host_end_id: str = "A",
    valid_ends: Sequence[str] = ("A", "B"),
    target_ends: Sequence[str] = ("B",),
) -> tuple[list[tuple[int, int]] | None, tuple[str, str] | None]:
    """Locate verbatim quote in turns[turn-1]; only raise QUOTE_AMBIGUOUS on genuine conflict."""
    if not is_exact_int(turn) or not (1 <= turn <= len(turns)):
        return None, ("DRAFT_QUOTE", "轮次 turn 必须为有效 1 起始整数")
    if not isinstance(quote, str) or not quote.strip():
        return None, ("DRAFT_QUOTE", "引文 quote 必须为非空原话")
    text = turns[turn - 1]
    occs: list[tuple[int, int]] = []
    pos = text.find(quote)
    while pos != -1:
        occs.append((pos, pos + len(quote)))
        pos = text.find(quote, pos + 1)
    if not occs:
        return None, ("QUOTE_NOT_FOUND", "引文未在指定轮次原文中出现（疑似幻觉）")
    if len(occs) == 1:
        return occs, None

    clauses = [clause_for_span(text, sp) for sp in occs]
    for sp, cl in zip(occs, clauses):
        if span_hits_question(text, sp) or _clause_has_unresolved_conflict(
            cl,
            field,
            claim_value,
            host_end_id=host_end_id,
            valid_ends=valid_ends,
            target_ends=target_ends,
        ):
            return None, ("QUOTE_AMBIGUOUS", "引文在同轮原文中出现多次且存在未解析否定、条件分支或疑问冲突，请补充上下文以唯一定位")

    # For end-scoped claims (locks / max_moved_by_end), prevent silent cross-end ambiguity.
    if isinstance(claim_value, dict) and isinstance(claim_value.get("end_id"), str) and claim_value["end_id"].strip():
        want_end = claim_value["end_id"].strip().upper()
        end_sets = [
            _clause_mentions_ends(cl, host_end_id=host_end_id, valid_ends=valid_ends, target_ends=target_ends)
            for cl in clauses
        ]
        all_mentioned = set().union(*end_sets)
        if len(all_mentioned) > 1:
            matched = [sp for sp, es in zip(occs, end_sets) if es == {want_end}]
            if len(matched) == 1:
                return matched, None
            return None, ("QUOTE_AMBIGUOUS", "引文在同轮原文中跨越多个不同端别上下文，请补充端别上下文以唯一定位")

    return occs, None
