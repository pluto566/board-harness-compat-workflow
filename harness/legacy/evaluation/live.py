"""Plan one bounded DeepSeek batch and replay sanitized provider receipts."""

from datetime import datetime
from decimal import Decimal

from ..providers import (
    MODELS, SYSTEM_PROMPT, TIMEOUT_SECONDS, TOKENS_PER_MILLION, ProviderError, _Settings, _check_budget,
    _parse_object, _request_body, _settings, extract_deepseek,
)
from ..snapshot import require
from .suite import RETEST_SUITE

REQUEST_FIELDS = ("request_parameters", "request_sha256", "input_sha256", "prompt_sha256")
APPROVAL_SCHEMA = "harness-retest-approval/1"


def require_live_suite(suite):
    require(suite.name == RETEST_SUITE, "EVAL_APPROVAL", "suite", "首批工单已用于开发，真实复测请使用 m4-retest")


def verify_approval(suite, plan, approval):
    require_live_suite(suite)
    source = "approval"
    require(isinstance(approval, dict) and approval.get("schema") == APPROVAL_SCHEMA
            and approval.get("decision") == "approved" and approval.get("suite_id") == suite.freeze["suite_id"]
            and isinstance(approval.get("reviewer"), str) and approval["reviewer"].strip(),
            "EVAL_APPROVAL", source, "需要真人签核本次冻结摘要")
    try:
        signed_at = datetime.fromisoformat(approval.get("signed_at"))
    except (ValueError, TypeError):
        signed_at = None
    require(signed_at is not None and signed_at.utcoffset() is not None,
            "EVAL_APPROVAL", source, "签核时间须含时区")
    require(approval.get("policy") == plan["policy"], "EVAL_APPROVAL", source, "模型或整批限额与签核不同")


def _requests(suite, settings):
    requests = []
    for work in suite.orders:
        for number, turns in work.prefixes():
            meta = {}
            body = _request_body(settings, turns, meta)
            requests.append({"call_number": len(requests) + 1, "order_id": work.order_id, "round": number,
                             "request_bytes": len(body), **meta})
    return requests


def _plan(suite, settings):
    calls = suite.freeze["round_count"]
    policy = _check_budget(settings, calls, {}, None)
    requests = _requests(suite, settings)
    reservation = Decimal(policy["limits"]["reserved_usd_per_call"])
    return {"provider": "deepseek", "planned_calls": calls, "policy": policy, "requests": requests,
            "largest_request_bytes": max(row["request_bytes"] for row in requests),
            "reserved_usd_total": str(calls * reservation), "timeout_seconds": TIMEOUT_SECONDS, "retries": 0}


def preflight(suite, *, live):
    return _plan(suite, _settings({}, require_key=live))


def replay_plan(suite, plan):
    policy = plan["policy"]
    limits = policy["limits"]
    settings = _Settings(None, policy["model"], limits["max_calls"], limits["max_request_bytes"],
                         limits["max_output_tokens"], Decimal(limits["max_usd"]))
    return _plan(suite, settings)


def reservation(request, policy):
    return {"schema": "evaluation-reservation/1", "request": request, "policy": policy}


def call_model(turns, request, policy):
    """The caller records the reservation before invoking this function."""
    try:
        _, receipt = extract_deepseek(turns, call_number=request["call_number"], previous_policy=policy)
    except ProviderError as exc:
        receipt = exc.record
    version = ("reported" if receipt.get("model_version")
               else "not_disclosed" if receipt.get("model_returned") and receipt.get("error_code") != "MODEL_MISMATCH"
               else "unavailable")
    return {"schema": "evaluation-receipt/1", "order_id": request["order_id"], "round": request["round"],
            "version_status": version, "provider": receipt}


def _parse_saved_draft(receipt):
    raw = receipt.get("response_raw")
    error = receipt.get("error_code")
    if error:
        if error == "INVALID_DRAFT" and raw is not None:
            try:
                _parse_object(raw, {}, error, "离线解析失败")
            except ProviderError:
                return None
            require(False, "EVAL_RECEIPT", "response_raw", "原草稿错误无法复现")
        if error == "INCOMPLETE_RESPONSE":
            require(isinstance(raw, str) and (receipt.get("finish_reason") != "stop" or not raw.strip()),
                    "EVAL_RECEIPT", "response_raw", "原截断或空响应无法复现")
        return None
    require(receipt["attempted"] is True and receipt.get("finish_reason") == "stop" and isinstance(raw, str),
            "EVAL_RECEIPT", "response_raw", "成功调用需要保存完整抽取响应")
    return _parse_object(raw, {}, "INVALID_DRAFT", "离线模型草稿解析失败")


def receipt_outcome(saved, request, policy, path):
    receipt = saved["provider"]
    require(saved["schema"] == "evaluation-receipt/1" and saved["order_id"] == request["order_id"]
            and saved["round"] == request["round"] and receipt["provider"] == "deepseek"
            and type(receipt["attempted"]) is bool, "EVAL_RECEIPT", path, "模型回执身份不符")
    if receipt["attempted"]:
        require(receipt["call_number"] == request["call_number"] and receipt["model_requested"] == policy["model"]
                and receipt["limits"] == policy["limits"] and all(receipt[k] == request[k] for k in REQUEST_FIELDS)
                and receipt.get("started_at") and receipt.get("finished_at"),
                "EVAL_RECEIPT", path, "已尝试调用与冻结请求或批次限额不符")
    failure = None
    if "error_code" in receipt:
        failure = {"code": receipt["error_code"], "detail": receipt["error"]}
    draft = _parse_saved_draft(receipt)
    return {"draft": draft, "failure": failure, "receipt": path}


def accounting(receipts, plan):
    peak_input, peak_output = MODELS[plan["policy"]["model"]][1:]
    attempted = [row["provider"] for row in receipts if row["provider"]["attempted"]]
    usage = [row["usage"] for row in attempted if row["usage_status"] == "reported"]
    prompt = sum(row["prompt_tokens"] for row in usage)
    completion = sum(row["completion_tokens"] for row in usage)
    peak_estimate = (prompt * peak_input + completion * peak_output) / TOKENS_PER_MILLION
    return {"planned_calls": plan["planned_calls"], "attempted_calls": len(attempted),
            "usage_reported_calls": len(usage), "usage_unknown_calls": len(attempted) - len(usage),
            "known_prompt_tokens": prompt, "known_completion_tokens": completion,
            "known_usage_peak_usd": str(peak_estimate) if usage else None,
            "reserved_usd_total": plan["reserved_usd_total"]}
