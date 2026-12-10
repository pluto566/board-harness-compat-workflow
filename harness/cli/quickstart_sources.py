"""Prepare versioned EDA evidence for the diff-epro2 quickstart."""

from __future__ import annotations

import tempfile
from hashlib import file_digest
from pathlib import Path

from ..adapters.jlceda_export import SUPPORTED_EPRJ_SUFFIXES, LcedaExportError, export_jlceda_project
from ..adapters.jlceda_export_helpers import eprj_project_files
from ..evidence import validate_safe_output_dir
from ..io_utils import ConfirmationRequiredV2, atomic_write_bytes, atomic_write_json, manifest_id, strict_json_object

_JLCEDA_PROJECT_SUFFIXES = frozenset((*SUPPORTED_EPRJ_SUFFIXES, ".epro2"))


def _sha256_file(path: Path) -> str:
    with path.open("rb") as handle:
        return file_digest(handle, "sha256").hexdigest()


def _evidence_files(source: Path) -> list[Path]:
    if source.suffix.lower() == ".kicad_net" and not source.is_dir():
        pcb = source.with_suffix(".kicad_pcb")
        return [source, pcb] if pcb.is_file() else [source]
    export_file = source / "export.json" if source.is_dir() else source
    sums = export_file.parent / "SHA256SUMS"
    files = [export_file, *sorted(export_file.parent.glob("*.net"))]
    return [*files, sums] if sums.is_file() else files


def _project_digest(project_file: Path, pcb_name: str | None, out_root: Path) -> str:
    files = (
        [(project_file, Path(project_file.name))]
        if project_file.suffix.lower() == ".epro2"
        else eprj_project_files(project_file, out_root)
    )
    return manifest_id({
        "project": project_file.name,
        "pcb_name": pcb_name,
        "files": {rel.as_posix(): _sha256_file(path) for path, rel in files},
    })


def _cached_export_matches(export_dir: Path, project_digest: str) -> bool:
    receipt = export_dir / "source.json"
    try:
        cached = strict_json_object(receipt.read_bytes(), str(receipt))
        return cached == {
            "project_digest": project_digest,
            "files": {path.name: _sha256_file(path) for path in _evidence_files(export_dir)},
        }
    except (FileNotFoundError, ConfirmationRequiredV2):
        return False


def _export_project_revision(
    project_file: Path, pcb_name: str | None, lceda_exe: str | None,
    export_dir: Path, out_root: Path, project_digest: str,
) -> None:
    with tempfile.TemporaryDirectory(prefix="harness-native-export-") as tmp:
        staging = Path(tmp)
        export_jlceda_project(project_file, staging, board=pcb_name, lceda_exe=lceda_exe)
        if _project_digest(project_file, pcb_name, out_root) != project_digest:
            raise LcedaExportError(f"工程在导出期间有变更，请保存工程后重跑: {project_file}")
        files = _evidence_files(staging)
        digests = {path.name: atomic_write_bytes(export_dir / path.name, path.read_bytes()) for path in files}
        for obsolete in _evidence_files(export_dir):
            if obsolete.name not in digests:
                obsolete.unlink()
        atomic_write_json(export_dir / "source.json", {"project_digest": project_digest, "files": digests})


def prepare_board_source(
    board_id: str, src_path: Path, pcb_name: str | None, out_root: Path, *, lceda_exe: str | None, overwrite: bool,
) -> tuple[Path, str]:
    """Return a usable EDA source and the digest that identifies its version."""
    if not src_path.exists():
        raise FileNotFoundError(f"找不到板卡 {board_id!r} 的数据源: {src_path}")
    if (src_path / "export.json").is_file() or (
        src_path.is_file() and (src_path.name.lower() == "export.json" or src_path.suffix.lower() == ".kicad_net")
    ):
        return src_path, manifest_id({path.name: _sha256_file(path) for path in _evidence_files(src_path)})

    if src_path.is_file() and src_path.suffix.lower() in _JLCEDA_PROJECT_SUFFIXES:
        project_file = src_path
    elif src_path.is_dir():
        eprj = [p for p in sorted(src_path.iterdir()) if p.is_file() and p.suffix.lower() in SUPPORTED_EPRJ_SUFFIXES]
        if len(eprj) != 1:
            msg = f"包含多个工程文件: {', '.join(p.name for p in eprj)}" if eprj else "既无 export.json 也无 .eprj* 工程文件"
            raise ValueError(f"目录 {src_path} {msg}")
        project_file = eprj[0]
    else:
        raise ValueError(f"不支持的板卡数据源格式: {src_path}")

    project_digest = _project_digest(project_file, pcb_name, out_root)
    export_dir = validate_safe_output_dir(out_root / "exports" / project_digest)
    if not overwrite and _cached_export_matches(export_dir, project_digest):
        return export_dir, project_digest
    _export_project_revision(project_file, pcb_name, lceda_exe, export_dir, out_root, project_digest)
    return export_dir, project_digest
