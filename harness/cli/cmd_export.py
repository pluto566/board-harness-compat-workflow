"""CLI subcommand handler for `export-jlceda`."""

from __future__ import annotations

import argparse
from pathlib import Path

from ..adapters.jlceda_export import LcedaExportError, export_jlceda_project
from ..evidence import validate_safe_output_dir
from .common import EXIT_OK, _emit_error, _emit_json


def _cmd_export_jlceda(args: argparse.Namespace) -> int:
    as_json = bool(getattr(args, "json", False))
    safe_out = validate_safe_output_dir(args.out)
    try:
        result = export_jlceda_project(
            args.project_path,
            safe_out,
            board=args.board,
            lceda_exe=args.lceda_exe,
            file_type=args.file_type,
            keep_temp=bool(args.keep_temp),
        )
    except LcedaExportError as exc:
        return _emit_error(str(exc), as_json=as_json, code="LCEDA_EXPORT_ERROR")

    if as_json:
        _emit_json(result)
    else:
        print(f"[EXPORT OK] {result['source_path']} -> {result['out_dir']}")
        print(f"  export.json : {result['export_json']} ({result['sha256']['export.json'][:16]}...)")
        net_name = Path(result["netlist"]).name
        print(f"  netlist     : {result['netlist']} ({result['sha256'][net_name][:16]}...)")
        print(f"  SHA256SUMS  : {result['sha256sums']}")
        if result.get("pcbs"):
            pcbs_str = ", ".join(str(x) for x in result["pcbs"])
            print(f"  pcbs        : {pcbs_str} (pages={result['schematic_pages']}, sch_comps={result['sch_components']})")
        if result.get("temp_dir"):
            print(f"  temp_dir    : {result['temp_dir']}")
    return EXIT_OK
