"""CLI subcommand handler for `catalog` (list, show, check-mating, view)."""

from __future__ import annotations

import argparse
from pathlib import Path

from ..catalog import ConnectorCatalog, resolve_visual_position
from .common import EXIT_NEEDS_CONFIRMATION, EXIT_OK, EXIT_UNSAT, _emit_error, _emit_json


def _cmd_catalog(args: argparse.Namespace) -> int:
    catalog = ConnectorCatalog.builtin()
    if getattr(args, "catalog", None):
        catalog = catalog.merge_json_file(Path(args.catalog))
    action = args.catalog_cmd

    if action == "list":
        parts = catalog.list_parts(series=args.series)
        if args.json:
            _emit_json(
                {
                    "count": len(parts),
                    "digest": catalog.digest(),
                    "parts": [
                        {
                            "part_number": s.part_number,
                            "manufacturer": s.manufacturer,
                            "series": s.series,
                            "gender": s.gender,
                            "rows": s.rows,
                            "circuits": s.circuits,
                            "pitch_um": s.pitch_um,
                            "keying_code": s.keying.keying_code,
                            "lcsc_part": s.lcsc_part,
                        }
                        for s in parts
                    ],
                }
            )
        else:
            print(f"ConnectorCatalog ({len(parts)} parts, digest={catalog.digest()[:12]}):")
            for s in parts:
                print(
                    f"  - {s.part_number:<18} {s.manufacturer:<10} {s.series:<14} "
                    f"{s.gender:<8} {s.rows}x{s.circuits // max(1, s.rows):<3} "
                    f"pitch={s.pitch_um}um key={s.keying.keying_code}"
                )
        return EXIT_OK

    if action == "show":
        spec = catalog.lookup(args.part)
        if spec is None:
            return _emit_error(f"知识库未找到料号/封装: {args.part!r}", as_json=args.json, code="PART_NOT_FOUND")
        if args.json:
            _emit_json(spec.to_dict())
        else:
            print(f"料号: {spec.part_number} ({spec.manufacturer} / {spec.series} / {spec.gender})")
            print(
                f"排×芯: {spec.rows}x{spec.circuits // max(1, spec.rows)} ({spec.circuits}p) "
                f"| 间距: {spec.pitch_um} um | LCSC: {spec.lcsc_part or '-'}"
            )
            print(
                f"防呆: keying={spec.keying.keying_code} feature={spec.keying.key_feature} "
                f"anti_reverse={spec.keying.anti_reverse} symmetric={spec.keying.symmetric_ambiguous}"
            )
            print(
                f"对配料号: {', '.join(spec.mating_parts) or '-'} "
                f"| 压接端子: {', '.join(spec.terminal_parts) or '-'}"
            )
            print(f"引用出处: {'; '.join(spec.citations) or '-'}")
        return EXIT_OK

    if action == "check-mating":
        res = catalog.check_mating(args.header, args.housing)
        if args.json:
            _emit_json(res.to_dict())
        else:
            status = "COMPATIBLE" if res.compatible else "INCOMPATIBLE"
            print(f"[{status}] {res.reason}")
            for w in res.warnings:
                print(f"  WARNING: {w}")
        return EXIT_OK if res.compatible else EXIT_UNSAT

    if action == "view":
        spec = catalog.lookup(args.part)
        if spec is None:
            return _emit_error(f"知识库未找到料号/封装: {args.part!r}", as_json=args.json, code="PART_NOT_FOUND")
        res = resolve_visual_position(
            spec,
            face=args.face,
            key_orientation=args.key,
            position=args.pos,
            reference_edge=args.edge,
            row=args.row,
        )
        if args.json:
            _emit_json(res.to_dict())
        else:
            if res.resolved:
                print(f"[RESOLVED] {res.reason} | cavity_order={list(res.cavity_order)} | mirrored={res.mirrored}")
            else:
                print(f"[UNRESOLVED] {res.reason} (ambiguous_orientation={res.ambiguous_orientation})")
        return EXIT_OK if res.resolved else EXIT_NEEDS_CONFIRMATION

    raise ValueError(f"未知 catalog 子命令: {action!r}")
