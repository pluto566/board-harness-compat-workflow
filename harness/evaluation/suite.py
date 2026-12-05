"""Load the precommitted holdout bytes and original EDA evidence."""

from dataclasses import dataclass

from ..evidence import verify_evidence
from ..orders import ORDER_FIELDS
from ..snapshot import ROOT, Issue, json_object, manifest_id, read_bytes, read_manifest_files, require

FIRST_SUITE = "frozen"
RETEST_SUITE = "m4-retest"
FREEZE = f"eval/{FIRST_SUITE}/manifest.json"
ORDERS = f"eval/{FIRST_SUITE}/orders.json"
DEMOS = ("cases/case01_reuse.json", "cases/case02_repin.json", "cases/case03_unsat.json")
FROZEN_ID = "febb0f2b3c73849cde4e69d2bf4b6efc0780a258d929a10ce5799623be86bd84"
RETEST_ID = "6ed6123d78b4730eada69d1d0449c733cf4a51093d75e105fa8b1ddcc1e5fb3b"
SNAPSHOT = "runs/eda01"


@dataclass(frozen=True)
class WorkOrder:
    order_id: str
    group: str
    group_index: int
    turns: tuple[str, ...]
    labels: tuple[dict, ...]
    order_file: str
    label_file: str

    def prefixes(self):
        for number in range(1, len(self.turns) + 1):
            yield number, list(self.turns[:number])


@dataclass(frozen=True)
class Suite:
    name: str
    freeze: dict
    inputs: dict[str, bytes]
    orders: tuple[WorkOrder, ...]
    demo_labels: tuple[dict, ...]

    def evidence(self):
        evidence = verify_evidence(ROOT, snapshot_path=ROOT / SNAPSHOT)
        if isinstance(evidence, Issue):
            require(False, evidence.code, evidence.source, evidence.detail)
        require(evidence.snapshot_id == self.freeze["snapshot_id"], "EVAL_EVIDENCE", SNAPSHOT,
                "评测需要冻结时指定的客户端快照及其原独立登记")
        return evidence


def _validate_rounds(group, label_file):
    rounds = group["rounds"]
    require(isinstance(rounds, list) and 1 <= len(rounds) <= 2, "EVAL_LABELS", label_file, "每组应有一至两轮标注")
    for row in rounds:
        require(isinstance(row, dict) and isinstance(row.get("fields"), dict)
                and row["fields"].keys() == ORDER_FIELDS, "EVAL_LABELS", label_file, "标注需列出全部工单字段")
        require(row.get("verdict") in ("PASS", "REPIN", "UNSAT", "NEEDS_CONFIRMATION")
                and isinstance(row.get("question_codes"), list), "EVAL_LABELS", label_file, "标注缺少状态或追问码")
    return tuple(rounds)


def _work_orders(texts, groups, order_file, label_file):
    indexed = {}
    group_ids = set()
    for index, group in enumerate(groups):
        group_id = group["id"]
        require(group_id not in group_ids and bool(group["basis"]) and len(group["orders"]) >= 2,
                "EVAL_LABELS", label_file, "场景需独立分组并说明标注依据")
        group_ids.add(group_id)
        rounds = _validate_rounds(group, label_file)
        for key in group["orders"]:
            turns = texts.get(key)
            require(key not in indexed and isinstance(turns, list) and len(turns) == len(rounds)
                    and all(isinstance(t, str) and t.strip() for t in turns),
                    "EVAL_LABELS", label_file, f"{key} 的分组或标注轮次不符")
            indexed[key] = WorkOrder(key, group_id, index, tuple(turns), rounds, order_file, label_file)
    require(indexed.keys() == texts.keys(), "EVAL_LABELS", label_file, "工单和标注必须一一对应")
    return tuple(indexed[key] for key in sorted(indexed))


def load_suite(root=ROOT, *, name=FIRST_SUITE):
    known = {FIRST_SUITE: FROZEN_ID, RETEST_SUITE: RETEST_ID}
    require(name in known, "EVAL_SUITE", "suite", "未知评测集")
    base = f"eval/{name}"
    freeze_file, order_file, label_file = f"{base}/manifest.json", f"{base}/orders.json", f"{base}/annotations.json"
    manifest_bytes = read_bytes(root, freeze_file)
    freeze = json_object(manifest_bytes, freeze_file)
    digest = manifest_id({k: v for k, v in freeze.items() if k != "suite_id"})
    require(freeze.get("suite_id") == digest == known[name] and freeze.get("schema") == "harness-eval-freeze/1"
            and freeze.get("snapshot_path") == SNAPSHOT, "EVAL_FREEZE", freeze_file, "冻结登记与受信版本不一致")
    paths = (*DEMOS, label_file, order_file)
    inputs = read_manifest_files(root, freeze.get("files"), expected_paths=paths, manifest_path=freeze_file)
    orders, labels = json_object(inputs[order_file], order_file), json_object(inputs[label_file], label_file)
    require(orders.get("schema") == "harness-eval-orders/1" and labels.get("schema") == "harness-eval-labels/1",
            "EVAL_FREEZE", freeze_file, "工单或标注格式不受支持")
    work = _work_orders(orders["orders"], labels["groups"], order_file, label_file)
    require(len(work) == freeze["order_count"] and len(labels["groups"]) == freeze["group_count"]
            and sum(len(w.turns) for w in work) == freeze["round_count"]
            and tuple(item["path"] for item in labels["demos"]) == DEMOS,
            "EVAL_FREEZE", freeze_file, "工单、场景、轮次或主演示计数不符")
    return Suite(name, freeze, {**inputs, freeze_file: manifest_bytes}, work, tuple(labels["demos"]))
