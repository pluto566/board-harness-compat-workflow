"""Read the byte-for-byte development snapshot before interpreting evidence."""

import csv
import hashlib
import io
import json
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType

ROOT = Path(__file__).resolve().parents[2]
BOARDS = ("mainA", "subB0", "subB1")
CAVITIES = (1, 2, 3, 4)
INVENTORY = ("H01", "H02")
MANIFEST = "fixtures/m1_snapshot.json"
DEVELOPMENT_SNAPSHOT_ID = "33ae0025eebf19aa9d28f5ba29377215409f2b29e692ab085542e78626f2baa2"
PIN_TABLE = "pintable/board_endpoints.csv"
CONNECTOR_TABLE = "pintable/connector_board_side.csv"
VIEW_TABLE = "pintable/views.csv"
ROLE_TABLE = "pintable/roles.json"
POLICY = "pintable/solver_policy.json"


def project_paths(board):
    root = f"fixtures/boards/{board}"
    sch = f"{root}/sch/Schematic1"
    return (f"{root}/{board}.eprj3", f"{sch}/Schematic1.ecfg",
            f"{sch}/P1.esch2", f"{root}/pcb/PCB1.epcb2", f"{sch}/Schematic1.evar")


def export_paths(board):
    root = f"exports/{board}"
    return f"{root}/export.json", f"{root}/{board}.net", f"{root}/SHA256SUMS"


def inventory_path(harness_id):
    return f"pintable/harnesses/{harness_id}.json"


EVIDENCE_PATHS = tuple(sorted((
    PIN_TABLE, CONNECTOR_TABLE, VIEW_TABLE, ROLE_TABLE, POLICY,
    "docs/2026-12-04-首轮验证.md", "docs/connector-jst-xh4.md",
    "docs/img/jst-xh-p2-pcb-layout.png", "docs/img/jst-xh-p4-housing.png",
    "docs/img/jst-xh-p5-header.png",
    *(path for b in BOARDS for path in (*project_paths(b), *export_paths(b), f"fixtures/designs/{b}.json")),
    *(inventory_path(h) for h in INVENTORY),
)))


@dataclass(frozen=True)
class Issue:
    code: str
    source: str
    detail: str


class ConfirmationRequired(ValueError):
    def __init__(self, code, source, detail):
        super().__init__(f"{source}: {detail}")
        self.issue = Issue(code, source, detail)


def require(condition, code, source, detail):
    if not condition:
        raise ConfirmationRequired(code, source, detail)


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def file_entry(path, data):
    return {"path": path, "size": len(data), "sha256": sha256(data)}


def json_bytes(value):
    return (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def manifest_id(body):
    canonical = json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return sha256(canonical.encode("utf-8"))


def read_bytes(root, path):
    try:
        return (root / path).read_bytes()
    except FileNotFoundError as exc:
        raise ConfirmationRequired("MISSING_EVIDENCE", path, "缺少文件") from exc
    except OSError as exc:
        raise ConfirmationRequired("UNREADABLE_EVIDENCE", path, f"读取失败（{exc.strerror}）") from exc


def _unique_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"重复 JSON 键 {key!r}")
        result[key] = value
    return result


def _invalid_constant(value):
    raise ValueError(f"非法 JSON 数值 {value}")


def json_object(data, source):
    try:
        result = json.loads(data, object_pairs_hook=_unique_keys, parse_constant=_invalid_constant)
    except (ValueError, RecursionError) as exc:
        raise ConfirmationRequired("INVALID_JSON", source, str(exc)) from exc
    require(isinstance(result, dict), "INVALID_JSON", source, "需要 JSON 对象")
    return result


def csv_rows(data, source, columns):
    try:
        reader = csv.DictReader(io.StringIO(data.decode("utf-8"), newline=""), strict=True)
        require(reader.fieldnames == columns.split(","), "CSV_SCHEMA", source, f"应有列 {columns}")
        for row in reader:
            location = f"{source}:{reader.line_num}"
            require(None not in row and None not in row.values(), "CSV_SCHEMA", location, "字段数量与表头不符")
            yield location, row
    except (UnicodeError, csv.Error) as exc:
        raise ConfirmationRequired("CSV_SCHEMA", source, str(exc)) from exc


@dataclass(frozen=True)
class Snapshot:
    snapshot_id: str
    files: Mapping[str, bytes]
    bindings: Mapping[str, Mapping[str, str]]
    source: str = "development-snapshot/1"

    def json(self, path):
        return json_object(self.files[path], path)


def read_manifest_files(root, entries, expected_paths=EVIDENCE_PATHS, manifest_path=MANIFEST):
    require(isinstance(entries, list) and all(isinstance(e, dict) for e in entries),
            "MANIFEST_SCHEMA", manifest_path, "files 应为文件记录数组")
    paths = [e.get("path") for e in entries]
    source = f"{manifest_path}#files"
    expected = set(expected_paths)
    seen = set()
    for i, path in enumerate(paths):
        require(isinstance(path, str) and path in expected, "MANIFEST_FILES", f"{source}[{i}]",
                f"未受控或缺少路径 {path!r}")
        require(path not in seen, "MANIFEST_FILES", f"{source}[{i}]", f"重复条目 {path}")
        seen.add(path)
    require(seen == expected, "MANIFEST_FILES", source, f"缺少条目 {sorted(expected - seen)}")
    require(tuple(paths) == expected_paths, "MANIFEST_FILES", source, "文件条目需要按相对路径排序")
    files = {}
    for entry in entries:
        path = entry["path"]
        data = read_bytes(root, path)
        digest = sha256(data)
        size = entry.get("size")
        require(type(size) is int and len(data) == size and digest == entry.get("sha256"),
                "SNAPSHOT_DIGEST", path,
                f"清单预期 {size} B / {entry.get('sha256')}，实际 {len(data)} B / {digest}")
        files[path] = data
    return MappingProxyType(files)


def read_snapshot(root=ROOT, *, trusted_id=None):
    # trusted_id comes from the application or test fixture. It is never read from an order.
    trusted_id = DEVELOPMENT_SNAPSHOT_ID if trusted_id is None else trusted_id
    manifest = json_object(read_bytes(root, MANIFEST), MANIFEST)
    recorded = manifest.pop("snapshot_id", None)
    require(recorded == trusted_id and manifest_id(manifest) == trusted_id,
            "UNAPPROVED_SNAPSHOT", f"{MANIFEST}#snapshot_id", f"需要已审核的清单 {trusted_id}")
    require(manifest.get("schema") == "development-snapshot/1",
            "MANIFEST_SCHEMA", MANIFEST, "不支持的清单格式")
    bindings = manifest.get("boards")
    fields = {"board_uuid", "schematic_uuid", "sheet_uuid", "pcb_uuid"}
    require(isinstance(bindings, dict) and set(bindings) == set(BOARDS)
            and all(isinstance(b, dict) and set(b) == fields
                    and all(isinstance(v, str) and v for v in b.values()) for b in bindings.values()),
            "MANIFEST_BOARDS", f"{MANIFEST}#boards", "三块板须各有板、原理图、图页及 PCB UUID")
    uuids = [value for board in bindings.values() for value in board.values()]
    require(len(uuids) == len(set(uuids)), "MANIFEST_BOARDS", f"{MANIFEST}#boards", "UUID 有重复")
    files = read_manifest_files(root, manifest.get("files"))
    return Snapshot(recorded, files, MappingProxyType({
        board: MappingProxyType(binding) for board, binding in bindings.items()
    }))
