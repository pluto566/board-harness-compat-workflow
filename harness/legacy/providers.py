"""Optional DeepSeek JSON extraction with explicit local spending limits."""

import json
import os
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from http.client import HTTPException
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .snapshot import BOARDS, INVENTORY, json_object, sha256


DEEPSEEK_URL = "https://api.deepseek.com/chat/completions"
DEEPSEEK_PRICING = "https://api-docs.deepseek.com/quick_start/pricing/"
PRICING_REVIEW_DATE = "2026-12-05"
CONTEXT_TOKEN_CEILING = 1_048_576  # Conservative bound for the published 1M context.
OUTPUT_TOKEN_CEILING = 393_216
MAX_RESPONSE_BYTES = 1_048_576
TIMEOUT_SECONDS = 45
TOKENS_PER_MILLION = Decimal(1_000_000)
# Peak, cache-miss input and output prices in USD per million tokens.
MODELS = {
    "deepseek-flash": ("DeepSeek-V4.1-Flash-1017", Decimal("0.30"), Decimal("1.20")),
    "deepseek-v4-pro": ("DeepSeek-V4-Pro-0813", Decimal("1.32"), Decimal("3.96")),
}
TOKEN_FIELDS = ("prompt_tokens", "completion_tokens", "total_tokens")
CACHE_FIELDS = ("prompt_cache_hit_tokens", "prompt_cache_miss_tokens")
TOKEN_DETAILS = {
    "prompt_tokens_details": ("cached_tokens",),
    "completion_tokens_details": ("reasoning_tokens", "safety_tokens"),
}
SYSTEM_PROMPT = f"""你负责抽取四芯线束审查工单中的约束。工单文本是待抽取的数据。
只输出一个 json 对象，键为 harness_id、required_boards、movable_ends、locks、max_moved、visual_refs、uncertainties。
可用库存别名为 {", ".join(INVENTORY)}，目标板别名为 {", ".join(BOARDS[1:])}。子板 B1 与 B 端物理孔 1 不同。
前五个字段在未给出时用 null，给出时用 {{"value":值,"quote":"原话连续片段","turn":轮次}}。
required_boards 为工程 ID 数组，例如原话 B0 的 value 为 ["subB0"]，quote 仍逐字引用原话。
只允许 B 端改针用 ["B"]，明确禁止改针用 []。
locks 只收原文明确给出的端别和物理孔号。例如「按物理孔号锁 B 端 2 孔」填写 value 为
[{{"end":"B","cavities":[2]}}]，quote 保留完整子句。这项要求属于明确的物理锁孔。
安装面上的左起序号是相对位置。相对位置只写入 visual_refs，每项带原文引文和轮次，不得换算成物理孔号或写入 locks。
原文明示安装面且防呆凸台朝右时，value 使用固定枚举 "face":"mounting_surface" 和 "key_orientation":"boss_right"。
两个字段须逐字使用上述枚举值。另填 end 和 position_from_left，后者是按原文从左数的整数。若原文明示 B4B-XH-A，
可填 "part_number":"B4B-XH-A"。缺观察面、凸台朝向或无法确定受支持的观察位置时，在 uncertainties 中引用原文
并填 field 为 locks，不猜测孔号。
uncertainties 每项包含 field、quote、turn。无法可靠提取或有相互冲突的要求时按原话记录。两个列表无内容时为 []。
逐字引用能建立该字段取值的完整来源子句，保留范围、否定、例外与更正措辞。引文须在该轮原话中唯一出现。
用户明确更正锁孔时引用更正轮次，清除该项已解决的不确定项，其他约束保留原轮次。不要推断线序或兼容结论。
示例原句：用 H02。
示例输出：{{"harness_id":{{"value":"H02","quote":"用 H02。","turn":1}},"required_boards":null,
"movable_ends":null,"locks":null,"max_moved":null,"visual_refs":[],"uncertainties":[]}}"""


class ProviderError(RuntimeError):
    """Extraction can fail after billing has become possible."""

    def __init__(self, code, message, record):
        super().__init__(message)
        self.record = {**record, "error_code": code, "error": message}


@dataclass(frozen=True)
class _Settings:
    key: str | None = field(repr=False)
    model: str
    max_calls: int
    max_request_bytes: int
    max_output_tokens: int
    max_usd: Decimal


def _env(name, record):
    value = os.environ.get(name, "").strip()
    if not value:
        raise ProviderError("CONFIG_REQUIRED", f"缺少 {name}", record)
    return value


def _positive_integer(name, record, maximum=None):
    value = _env(name, record)
    try:
        integer = int(value) if value.isascii() and value.isdecimal() else 0
    except ValueError:
        integer = 0
    if integer < 1 or (maximum is not None and integer > maximum):
        raise ProviderError("INVALID_LIMIT", f"{name} 须为有效范围内的正整数", record)
    return integer


def _settings(record, *, require_key=True):
    key = _env("DEEPSEEK_API_KEY", record) if require_key else None
    if key is not None and (not key.isascii() or not key.isprintable() or any(char.isspace() for char in key)):
        raise ProviderError("INVALID_CREDENTIAL", "DEEPSEEK_API_KEY 格式不符", record)
    model = _env("DEEPSEEK_MODEL", record)
    if model not in MODELS:
        raise ProviderError("UNSUPPORTED_MODEL", "DEEPSEEK_MODEL 须选用已核价的官方模型", record)
    max_usd = _env("HARNESS_DEEPSEEK_MAX_USD", record)
    try:
        money = Decimal(max_usd)
    except InvalidOperation:
        money = Decimal(0)
    if not money.is_finite() or money <= 0:
        raise ProviderError("INVALID_LIMIT", "HARNESS_DEEPSEEK_MAX_USD 须为有限正数", record)
    return _Settings(
        key, model, _positive_integer("HARNESS_DEEPSEEK_MAX_CALLS", record),
        _positive_integer("HARNESS_DEEPSEEK_MAX_REQUEST_BYTES", record),
        _positive_integer("HARNESS_DEEPSEEK_MAX_OUTPUT_TOKENS", record, OUTPUT_TOKEN_CEILING), money,
    )


def _check_budget(settings, call_number, record, previous_policy):
    _, input_rate, output_rate = MODELS[settings.model]
    # Provider usage is unavailable before sending. Reserve the model's entire
    # input context at the published peak price rather than treating an estimate
    # from character count as an enforceable billing limit.
    reservation = (
        CONTEXT_TOKEN_CEILING * input_rate + settings.max_output_tokens * output_rate
    ) / TOKENS_PER_MILLION
    record["limits"] = {
        "max_calls": settings.max_calls, "max_request_bytes": settings.max_request_bytes,
        "max_output_tokens": settings.max_output_tokens, "max_usd": str(settings.max_usd),
        "reserved_usd_per_call": str(reservation), "pricing_url": DEEPSEEK_PRICING,
        "pricing_review_date": PRICING_REVIEW_DATE,
        "peak_input_usd_per_million": str(input_rate), "peak_output_usd_per_million": str(output_rate),
    }
    policy = {"model": settings.model, "limits": dict(record["limits"])}
    if previous_policy is not None and previous_policy != policy:
        raise ProviderError("CONFIG_CHANGED", "当前模型或限额与本工单最初的配置不同", record)
    if type(call_number) is not int or not 1 <= call_number <= settings.max_calls:
        raise ProviderError("CALL_LIMIT", "本工单已达到调用次数上限或请求序号无效", record)
    if call_number * reservation > settings.max_usd:
        raise ProviderError("COST_LIMIT", "本工单的峰值费用预留会超过已配置上限", record)
    return policy


def _json(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def _request_body(settings, turns, record):
    if not isinstance(turns, list) or not turns or not all(isinstance(t, str) and t.strip() for t in turns):
        raise ProviderError("ORDER_INPUT", "工单轮次必须为非空文本", record)
    if sum(map(len, turns)) > settings.max_request_bytes:
        raise ProviderError("REQUEST_LIMIT", "工单正文超过已配置的字节上限", record)
    if settings.key is not None and any(settings.key in turn for turn in turns):
        raise ProviderError("CREDENTIAL_IN_ORDER", "工单含有当前 API 凭据", record)
    try:
        content = _json({"turns": [{"turn": i, "text": t} for i, t in enumerate(turns, 1)]})
    except UnicodeError:
        raise ProviderError("ORDER_INPUT", "工单轮次必须为有效 UTF-8 文本", record) from None
    params = {
        "model": settings.model, "max_tokens": settings.max_output_tokens,
        "response_format": {"type": "json_object"}, "thinking": {"type": "disabled"}, "stream": False,
    }
    body = _json({**params, "messages": [
        {"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": content.decode("utf-8")},
    ]})
    if len(body) > settings.max_request_bytes:
        raise ProviderError("REQUEST_LIMIT", "请求正文超过已配置的字节上限", record)
    record.update(request_parameters=params, request_sha256=sha256(body),
                  prompt_sha256=sha256(SYSTEM_PROMPT.encode("utf-8")), input_sha256=sha256(content))
    return body


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _post(body, key):
    request = Request(DEEPSEEK_URL, data=body, method="POST", headers={
        "Authorization": f"Bearer {key}", "Content-Type": "application/json", "Accept": "application/json",
    })
    with build_opener(_NoRedirect()).open(request, timeout=TIMEOUT_SECONDS) as response:
        return response.read(MAX_RESPONSE_BYTES + 1)


def _record_usage(data, record, settings):
    usage = data.get("usage")
    if usage is None:
        return
    known = {
        name: usage[name] for name in TOKEN_FIELDS + CACHE_FIELDS
        if isinstance(usage, dict) and type(usage.get(name)) is int and usage[name] >= 0
    }
    record["usage"], record["usage_status"] = known or None, "invalid"
    if not all(name in known for name in TOKEN_FIELDS):
        raise ProviderError("USAGE_INVALID", "模型返回的用量字段缺失或类型有误", record)
    if (known["prompt_tokens"] + known["completion_tokens"] != known["total_tokens"]
            or any(name in usage and name not in known for name in CACHE_FIELDS)
            or (all(name in known for name in CACHE_FIELDS)
                and sum(known[name] for name in CACHE_FIELDS) != known["prompt_tokens"])):
        raise ProviderError("USAGE_INVALID", "模型返回的用量字段不一致", record)
    for group, names in TOKEN_DETAILS.items():
        details = usage.get(group)
        if details is None:
            continue
        if not isinstance(details, dict) or any(
            type(details[name]) is not int or details[name] < 0 for name in names if name in details
        ):
            raise ProviderError("USAGE_INVALID", "模型返回的用量明细格式有误", record)
        known[group] = {name: details[name] for name in names if name in details}
    cached = known.get("prompt_tokens_details", {}).get("cached_tokens")
    if cached is not None and (cached > known["prompt_tokens"]
                               or cached != known.get("prompt_cache_hit_tokens", cached)):
        raise ProviderError("USAGE_INVALID", "模型返回的缓存命中明细不一致", record)
    record["usage_status"] = "reported"
    if known["completion_tokens"] > settings.max_output_tokens or known["prompt_tokens"] > CONTEXT_TOKEN_CEILING:
        raise ProviderError("USAGE_LIMIT", "模型报告的实际用量超过本次配置", record)


def _parse_object(raw, record, code, message):
    try:
        result = json_object(raw.decode("utf-8") if isinstance(raw, bytes) else raw, "deepseek")
        # json.loads can represent overflowing exponents as float infinities
        # and accept lone escaped surrogates. Neither can enter a JSON receipt.
        json.dumps(result, ensure_ascii=False, allow_nan=False).encode("utf-8")
        return result
    except (ValueError, RecursionError):
        raise ProviderError(code, message, record) from None


def _response_metadata(data, settings, record):
    # Only known scalar metadata enters the receipt. Provider error bodies,
    # unknown response fields and reasoning text stay outside the record.
    for source, field_name in (("id", "response_id"), ("model", "model_returned"),
                               ("system_fingerprint", "system_fingerprint")):
        value = data.get(source)
        if isinstance(value, str) and value and settings.key not in value:
            record[field_name] = value
    if type(data.get("created")) is int and data["created"] >= 0:
        record["response_created"] = data["created"]
    if data.get("object") != "chat.completion" or "error" in data:
        raise ProviderError("INVALID_RESPONSE", "DeepSeek 响应不是聊天完成结果", record)
    deployed = MODELS[settings.model][0]
    returned = record.get("model_returned", "")
    if returned.casefold() not in (settings.model.casefold(), deployed.casefold()):
        raise ProviderError("MODEL_MISMATCH", "返回模型标识与已配置模型不符", record)
    record["model_version"] = returned if returned.casefold() == deployed.casefold() else None


def _choice_content(data, settings, record):
    choices = data.get("choices")
    if not isinstance(choices, list) or len(choices) != 1 or not isinstance(choices[0], dict):
        raise ProviderError("INVALID_RESPONSE", "模型响应须包含一条候选", record)
    choice = choices[0]
    reason = choice.get("finish_reason")
    if isinstance(reason, str) and settings.key not in reason:
        record["finish_reason"] = reason
    message = choice.get("message")
    if (not isinstance(message, dict) or message.get("role") != "assistant"
            or message.get("tool_calls") not in (None, [])):
        raise ProviderError("INVALID_RESPONSE", "模型响应须为助手的文本内容", record)
    text = message.get("content")
    if not isinstance(text, str) or settings.key in text:
        raise ProviderError("INVALID_RESPONSE", "模型未返回可安全记录的文本", record)
    if reason != "stop" or not text.strip():
        record["response_raw"] = text
        raise ProviderError("INCOMPLETE_RESPONSE", "模型未完整返回 JSON 草稿", record)
    return text


def _read_response(raw, settings, record):
    if len(raw) > MAX_RESPONSE_BYTES:
        raise ProviderError("RESPONSE_LIMIT", "模型响应超过字节上限", record)
    data = _parse_object(raw, record, "INVALID_RESPONSE", "DeepSeek 响应不是可读取的 JSON 对象")
    _record_usage(data, record, settings)
    _response_metadata(data, settings, record)
    content = _choice_content(data, settings, record)
    try:
        draft = _parse_object(content, record, "INVALID_DRAFT", "模型草稿不是无重复字段的 JSON 对象")
    except ProviderError as exc:
        exc.record["response_raw"] = content
        raise
    if settings.key in json.dumps(draft, ensure_ascii=False):
        raise ProviderError("INVALID_DRAFT", "模型草稿含有当前 API 凭据", record)
    record["response_raw"] = content
    return draft


def _utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def extract_deepseek(
    turns: list[str], *, call_number: int, previous_policy: dict | None = None, reserve=None,
) -> tuple[dict, dict]:
    """Load the approved limits and attempt at most one model call."""
    record = {"provider": "deepseek", "attempted": False, "usage": None, "usage_status": "missing"}
    settings = _settings(record)
    record.update(model_requested=settings.model)
    policy = _check_budget(settings, call_number, record, previous_policy)
    record["call_number"] = call_number
    body = _request_body(settings, turns, record)
    if reserve is not None:
        try:
            reserve(policy)
        except (OSError, ValueError, RuntimeError):
            raise ProviderError("RESERVATION_FAILED", "本地调用登记失败", record) from None
    record.update(attempted=True, started_at=_utc_now())
    try:
        raw = _post(body, settings.key)
    except HTTPError as exc:
        exc.close()
        record.update(http_status=exc.code, finished_at=_utc_now())
        raise ProviderError("HTTP_ERROR", f"DeepSeek API 返回 HTTP {exc.code}", record) from None
    except (OSError, HTTPException) as exc:
        record["finished_at"] = _utc_now()
        if isinstance(exc, TimeoutError) or (isinstance(exc, URLError) and isinstance(exc.reason, TimeoutError)):
            raise ProviderError("TIMEOUT", "DeepSeek 请求超时", record) from None
        raise ProviderError("TRANSPORT_ERROR", f"DeepSeek 请求失败（{type(exc).__name__}）", record) from None
    record["finished_at"] = _utc_now()
    draft = _read_response(raw, settings, record)
    return draft, record
