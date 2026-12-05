"""Command line entry point for export and offline regression."""

import argparse
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(prog="python -m harness")
    commands = parser.add_subparsers(dest="command", required=True)
    export = commands.add_parser("export", help="export a fresh EDA evidence snapshot")
    export.add_argument("--bundle", choices=("uart4",), required=True)
    export.add_argument("--out", type=Path, required=True)
    regress = commands.add_parser("regress", help="run offline regression")
    regress.add_argument("--suite", choices=("core",), required=True)
    regress.add_argument("--snapshot", type=Path, help="sealed EDA run directory")
    args = parser.parse_args()
    if args.command == "export":
        from .export import export_main

        return export_main(args.out)
    from tests.core_suite import run_core

    return run_core(args.snapshot) if args.snapshot is not None else run_core()


if __name__ == "__main__":
    raise SystemExit(main())
