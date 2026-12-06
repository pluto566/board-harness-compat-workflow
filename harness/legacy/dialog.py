"""Review, supplement, confirm and replay local work-order revisions."""

import json
import os
import re
import sys
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

from .evidence import verify_evidence
from .orders import normalize_order
from .recheck import RecheckError
from .snapshot import ROOT, ConfirmationRequired, Issue, json_bytes, json_object, manifest_id, sha256
from .workflow import needs_confirmation, review

STATUS = {"PASS": 0, "REPIN": 0, "UNSAT": 3, "NEEDS_CONFIRMATION": 4}
ORDER_ID = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,63}")
REVISION = re.compile(r"r[0-9]{3,}")
SCHEMA = "dialog-revision/1"


class DialogError(ValueError):
    """A revision could not be opened or published."""


def _engine_id():
    modules = sorted(Path(__file__).resolve().parent.glob("*.py"))
    return manifest_id({path.name: sha256(path.read_bytes().replace(b"\r\n", b"\n")) for path in modules})


def _scope(evidence, order):
    return {
        "harness_id": order.stock.harness_id,
        "required_boards": list(order.targets),
        "movable_ends": ["B"] if order.move_b else [],
        "locked_a": sorted(order.locks_a),
        "locked_b": sorted(order.locks_b),
        "protected_signals": sorted(evidence.protected_signals),
        "max_moved": order.max_moved,
    }


def _confirmation_id(record, scope):
    return manifest_id({
        "order_id": record["order_id"], "texts": record["texts"], "draft": record["draft"],
        "snapshot_id": record["snapshot_id"], "engine_id": record["engine_id"], "constraints": scope,
    })


def _interpret(record, evidence, candidate_path=None):
    from .draft import check_draft

    if isinstance(evidence, Issue):
        return needs_confirmation(evidence, record["snapshot_id"]), None, None
    if record["snapshot_id"] != evidence.snapshot_id:
        issue = Issue("SNAPSHOT_CHANGED", "snapshot_id", "当前核验的快照与工单记录不同")
        return needs_confirmation(issue, record["snapshot_id"]), None, None
    order_input = check_draft(record["draft"], record["texts"])
    order = normalize_order(order_input, evidence, "order")
    scope = _scope(evidence, order)
    digest = _confirmation_id(record, scope)
    if record["confirmed_digest"] is None:
        issue = Issue("ORDER_CONFIRMATION", "confirmation_digest", "请核对目标版本、库存、改端、锁孔和移动上限后确认")
        return needs_confirmation(issue, record["snapshot_id"]), scope, digest
    if record["confirmed_digest"] != digest:
        issue = Issue("CONFIRMATION_CHANGED", "confirmation_digest", "本次核验的约束与已确认摘要不同")
        return needs_confirmation(issue, record["snapshot_id"]), scope, digest
    return review(evidence, order_input, candidate_path=candidate_path), scope, digest


def _evaluate(record, evidence, candidate_path=None):
    if record["extraction_error"]:
        return {"error": record["extraction_error"], "plan": None}, None, None
    try:
        return _interpret(record, evidence, candidate_path)
    except ConfirmationRequired as exc:
        return needs_confirmation(exc.issue, record["snapshot_id"]), None, None
    except RecheckError as exc:
        if candidate_path is not None:
            candidate_path.unlink(missing_ok=True)
        return {"error": str(exc), "plan": None}, None, None


def _check_credentials(text):
    key = os.environ.get("DEEPSEEK_API_KEY", "").strip()
    if key and key in text:
        raise DialogError("输入含有当前 API 凭据，请移除后再提交")


def _provider_account(order_root):
    ledger = order_root / "provider-attempts"
    attempts = sorted(ledger.glob("*.json"), key=lambda path: path.name)
    prior_policy = None
    for number, path in enumerate(attempts, 1):
        record = json_object(path.read_bytes(), str(path))
        policy = record.get("policy")
        if (record.get("schema") != "provider-reservation/1" or record.get("call_number") != number
                or path.name != f"{number:09d}.json" or not isinstance(policy, dict)
                or (prior_policy is not None and policy != prior_policy)):
            raise DialogError("本工单的模型调用登记不连续或预算配置不一致")
        prior_policy = policy
    number = len(attempts) + 1

    def reserve(policy):
        ledger.mkdir(exist_ok=True)
        target = ledger / f"{number:09d}.json"
        with target.open("xb") as stream:
            stream.write(json_bytes({"schema": "provider-reservation/1", "call_number": number, "policy": policy}))
            stream.flush()
            os.fsync(stream.fileno())

    return number, prior_policy, reserve


def _extract(extractor, texts, draft_file, live, provider, order_root):
    if extractor == "rule":
        if draft_file is not None or live or provider is not None:
            raise DialogError("规则抽取只读取工单原文")
        from .draft import extract_rules

        return extract_rules(texts), None, None
    saved_draft = draft_file is not None
    if extractor != "model" or saved_draft == live or (live and provider != "deepseek"):
        raise DialogError("模型抽取请选择离线 --draft 文件，或显式指定 --provider deepseek --live")
    if not live:
        if provider is not None:
            raise DialogError("离线模型草稿从 --draft 读取")
        try:
            payload = draft_file.read_bytes()
            draft = json_object(payload, "model-draft")
            _check_credentials(json.dumps(draft, ensure_ascii=False))
            return draft, {"source": "saved-draft", "attempted": False}, None
        except (ConfirmationRequired, OSError) as exc:
            return None, {"source": "saved-draft", "attempted": False}, str(exc)
    from .providers import ProviderError, extract_deepseek

    call_number, prior_policy, reserve = _provider_account(order_root)
    try:
        draft, receipt = extract_deepseek(texts, call_number=call_number, previous_policy=prior_policy, reserve=reserve)
        return draft, receipt, None
    except ProviderError as exc:
        return None, exc.record, str(exc)


def _load_revision(path):
    record = json_object((path / "revision.json").read_bytes(), str(path / "revision.json"))
    version = record.get("revision")
    if (record.get("schema") != SCHEMA or type(version) is not int or version < 1
            or path.name != f"r{version:03d}" or path.parent.name != record.get("order_id")):
        raise DialogError(f"修订身份不一致 {path}")
    stated = record.pop("digest", None)
    if manifest_id(record) != stated:
        raise DialogError(f"修订摘要不符 {path}")
    record["digest"] = stated
    return record


def _history(order_root):
    paths = sorted(
        (path for path in order_root.iterdir() if REVISION.fullmatch(path.name)),
        key=lambda path: int(path.name[1:]),
    )
    history = []
    previous = None
    for number, path in enumerate(paths, 1):
        record = _load_revision(path)
        if record["revision"] != number or record.get("previous_digest") != previous:
            raise DialogError(f"修订链不连续 {path}")
        history.append(record)
        previous = record["digest"]
    return history


class Dialog:
    def __init__(self, orders_root=ROOT / "runs/orders", *, repo_root=ROOT):
        self.orders_root = orders_root
        self.repo_root = repo_root

    @contextmanager
    def _locked(self, order_id):
        if not isinstance(order_id, str) or not ORDER_ID.fullmatch(order_id):
            raise DialogError("工单编号需要由字母开头，只使用字母、数字、连字符或下划线")
        order_root = self.orders_root / order_id
        order_root.mkdir(parents=True, exist_ok=True)
        marker = order_root / ".lock"
        try:
            with marker.open("x", encoding="utf-8"):
                pass
        except FileExistsError as exc:
            raise DialogError(f"{order_id} 已有一个修订正在写入") from exc
        try:
            yield order_root, _history(order_root)
        finally:
            marker.unlink(missing_ok=True)

    def _evidence(self, snapshot):
        path = self.repo_root / snapshot if snapshot is not None else None
        return verify_evidence(self.repo_root, snapshot_path=path)

    def _snapshot_reference(self, snapshot):
        absolute = snapshot.resolve()
        base = self.repo_root.resolve()
        return absolute.relative_to(base).as_posix() if absolute.is_relative_to(base) else absolute.as_posix()

    def _publish(self, root, record, evidence):
        target = root / f"r{record['revision']:03d}"
        if target.exists():
            raise DialogError(f"修订已存在 {target}")
        with TemporaryDirectory(prefix=".revision-", dir=root) as directory:
            pending = Path(directory)
            result, scope, confirmation = _evaluate(record, evidence, pending / "candidate.json")
            record.update(result=result, constraints=scope, confirmation_digest=confirmation)
            record["exit_code"] = STATUS.get(result.get("verdict"), 1)
            record["created_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
            record["digest"] = manifest_id(record)
            (pending / "revision.json").write_bytes(json_bytes(record))
            pending.rename(target)
        return target, record

    def _prepare(self, order_root, history, text, snapshot, extractor, draft_file, live, provider):
        _check_credentials(text)
        previous = history[-1] if history else None
        texts = [*previous["texts"], text] if previous else [text]
        evidence = self._evidence(snapshot)
        draft, receipt, error = (None, None, None) if isinstance(evidence, Issue) else _extract(
            extractor, texts, draft_file, live, provider, order_root,
        )
        record = {
            "schema": SCHEMA, "order_id": order_root.name, "revision": len(history) + 1,
            "previous_digest": previous["digest"] if previous else None,
            "snapshot_path": snapshot,
            "snapshot_id": None if isinstance(evidence, Issue) else evidence.snapshot_id,
            "engine_id": _engine_id(), "texts": texts, "extractor": extractor, "draft": draft,
            "provider_receipt": receipt, "extraction_error": error, "confirmed_digest": None,
        }
        return record, evidence

    def start(self, order_id, text, *, snapshot=None, extractor="rule", draft_file=None, live=False, provider=None):
        with self._locked(order_id) as (root, history):
            if history:
                raise DialogError(f"{order_id} 已存在，请从当前修订续写")
            snapshot = self._snapshot_reference(snapshot) if snapshot is not None else None
            record, evidence = self._prepare(root, history, text, snapshot, extractor, draft_file, live, provider)
            return self._publish(root, record, evidence)

    def resume(self, order_id, revision, text, *, snapshot=None, draft_file=None, live=False, provider=None):
        with self._locked(order_id) as (root, history):
            previous = _current(history, revision)
            snapshot = self._snapshot_reference(snapshot) if snapshot is not None else previous["snapshot_path"]
            record, evidence = self._prepare(root, history, text, snapshot, previous["extractor"],
                                             draft_file, live, provider)
            return self._publish(root, record, evidence)

    def confirm(self, order_id, revision, approve):
        with self._locked(order_id) as (root, history):
            previous = _current(history, revision)
            wanted = previous["confirmation_digest"]
            if wanted is None or previous["confirmed_digest"] is not None:
                raise DialogError("请先补齐有效工单，再确认规范化摘要")
            evidence = self._evidence(previous["snapshot_path"])
            result, scope, digest = _evaluate(previous, evidence)
            if (previous["engine_id"] != _engine_id() or wanted != digest or result["plan"] is not None
                    or previous["constraints"] != scope):
                raise DialogError("快照、解释或程序版本发生变化，请重新核对工单")
            if not approve(scope, digest):
                raise DialogError("当前修订待确认")
            record = {key: value for key, value in previous.items() if key not in {
                "digest", "created_at", "result", "constraints", "confirmation_digest", "exit_code",
            }}
            record.update(revision=revision + 1, previous_digest=previous["digest"],
                          confirmed_digest=digest, provider_receipt=None)
            return self._publish(root, record, evidence)

    def replay(self, path):
        record = _load_revision(path)
        history = _history(path.parent)
        if record["engine_id"] != _engine_id():
            from .evaluation.legacy import compatible_m3_replay

            if not compatible_m3_replay(record["engine_id"]):
                raise DialogError("回放需要原运行的程序版本")
        if record["extraction_error"]:
            raise DialogError(f"原修订抽取失败，{record['extraction_error']}")
        if record["confirmed_digest"] is not None:
            previous = history[record["revision"] - 2] if record["revision"] > 1 else None
            if previous is None or previous["confirmation_digest"] != record["confirmed_digest"]:
                raise DialogError("原确认无法追溯到上一修订")
        evidence = self._evidence(record["snapshot_path"])
        result, constraints, digest = _evaluate(record, evidence)
        actual = [result, constraints, digest]
        expected = [record["result"], record["constraints"], record["confirmation_digest"]]
        if manifest_id(actual) != manifest_id(expected):
            raise DialogError("离线回放与已保存的约束或结论不一致")
        proof = result.get("recheck_proof", {}).get("candidate")
        if proof is not None:
            candidate = (path / "candidate.json").read_bytes()
            if len(candidate) != proof["size"] or sha256(candidate) != proof["sha256"]:
                raise DialogError("原候选文件摘要与复核证据不符")
        return record


def _current(history, requested):
    if not history or requested != history[-1]["revision"]:
        raise DialogError("请以当前最新修订为起点")
    return history[-1]


def _text(path):
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise DialogError(f"无法读取 UTF-8 工单 {path}") from exc
    if not text.strip():
        raise DialogError(f"工单缺少正文 {path}")
    return text.strip()


def _ask(scope, digest):
    print(json.dumps({"constraints": scope, "confirmation_digest": digest}, ensure_ascii=False, indent=2))
    try:
        return input("核对无误后输入「确认」。 ").strip() == "确认"
    except EOFError:
        return False


def dialog_main(args):
    dialog = Dialog()
    try:
        if args.command == "replay":
            record = dialog.replay(args.run.resolve())
            print(f"REPLAY PASS {record['order_id']} r{record['revision']:03d}")
            return 0
        if args.command == "confirm":
            path, record = dialog.confirm(args.id, args.from_revision, _ask)
        else:
            options = dict(snapshot=args.snapshot, draft_file=args.draft, live=args.live, provider=args.provider)
            if args.command == "review":
                path, record = dialog.start(args.id, _text(args.order), extractor=args.extractor, **options)
            else:
                path, record = dialog.resume(args.id, args.from_revision, _text(args.reply), **options)
    except DialogError as exc:
        print(exc, file=sys.stderr)
        return 2 if args.command != "replay" else 1
    except (ConfirmationRequired, OSError) as exc:
        print(exc, file=sys.stderr)
        return 1
    print(json.dumps({"revision_path": str(path), "constraints": record["constraints"],
                      "confirmation_digest": record["confirmation_digest"], **record["result"]},
                     ensure_ascii=False, indent=2))
    return record["exit_code"]
