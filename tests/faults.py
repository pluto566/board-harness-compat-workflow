"""Create isolated altered evidence bundles for regression checks."""

import json
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

from harness.snapshot import EVIDENCE_PATHS, MANIFEST, PIN_TABLE, ROOT, export_paths, manifest_id, sha256


def json_bytes(value):
    return json.dumps(value, ensure_ascii=False, indent=2).encode("utf-8") + b"\n"


@contextmanager
def bundle(changes, *, approve=False, alter_manifest=None):
    """approve creates a test-only trust root so semantic checks are reached."""
    with TemporaryDirectory(prefix="harness-fixture-") as directory:
        root = Path(directory)
        manifest = json.loads((ROOT / MANIFEST).read_bytes())
        for relative in EVIDENCE_PATHS:
            raw = changes[relative] if relative in changes else (ROOT / relative).read_bytes()
            if raw is not None:
                target = root / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(raw)
        approved = None
        if approve or alter_manifest:
            for entry in manifest["files"]:
                name = entry["path"]
                if name in changes and changes[name] is not None:
                    raw = changes[name]
                    entry.update(size=len(raw), sha256=sha256(raw))
            if alter_manifest:
                alter_manifest(manifest)
            manifest.pop("snapshot_id")
            manifest["snapshot_id"] = manifest_id(manifest)
            if approve:
                approved = manifest["snapshot_id"]
        (root / MANIFEST).write_bytes(json_bytes(manifest))
        yield root, approved


def change_export(board, mutate, change_net=None):
    export, net, sums = export_paths(board)
    data = json.loads((ROOT / export).read_bytes())
    raw_net = (ROOT / net).read_bytes()
    if change_net:
        raw_net = change_net(raw_net)
        data["protel2"]["size"] = len(raw_net)
    mutate(data)
    payload = json_bytes(data)
    recorded = f"{sha256(payload)}  export.json\n{sha256(raw_net)}  {board}.net\n"
    return {export: payload, net: raw_net, sums: recorded.encode("ascii")}


def swapped_roles():
    original = (ROOT / PIN_TABLE).read_bytes()
    return {PIN_TABLE: b"\n".join(
        row.replace(b",SUB_TX,TX,out,", b",SUB_TX,RX,in,").replace(b",SUB_RX,RX,in,", b",SUB_RX,TX,out,")
        if row.startswith(b"subB1,") else row for row in original.split(b"\n")
    )}


def wrong_board_identity():
    other = json.loads((ROOT / export_paths("subB1")[0]).read_bytes())
    return change_export("subB0", lambda data: data.update(
        schematicPages=other["schematicPages"], pcbs=other["pcbs"],
    ))


def duplicate_terminal(field, collection):
    def mutate(data):
        records = next(c[collection] for c in data[field] if c["designator"] == "J1")
        records.append(records[0])
    return change_export("subB0", mutate)
