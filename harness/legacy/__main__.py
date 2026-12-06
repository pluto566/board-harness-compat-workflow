"""Command line entry point for evidence, work orders and evaluation."""

import argparse
from pathlib import Path


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -B -m harness legacy")
    commands = parser.add_subparsers(dest="command", required=True)
    export = commands.add_parser("export", help="export a fresh EDA evidence snapshot")
    export.add_argument("--bundle", choices=("uart4",), required=True)
    export.add_argument("--out", type=Path, required=True)
    regress = commands.add_parser("regress", help="run offline regression")
    regress.add_argument("--suite", choices=("core", "dialog"), required=True)
    regress.add_argument("--snapshot", type=Path, help="sealed EDA run directory")
    review = commands.add_parser("review", help="start a work order")
    review.add_argument("--order", type=Path, required=True)
    review.add_argument("--extractor", choices=("rule", "model"), default="rule")
    resume = commands.add_parser("resume", help="supply answers for the current revision")
    resume.add_argument("--reply", type=Path, required=True)
    confirm = commands.add_parser("confirm", help="confirm the normalized order")
    for command in (review, resume, confirm):
        command.add_argument("--id", required=True)
    for command in (resume, confirm):
        command.add_argument("--from", dest="from_revision", type=int, required=True)
    for command in (review, resume):
        command.add_argument("--snapshot", type=Path)
        command.add_argument("--draft", type=Path, help="saved quoted model draft for offline replay")
        command.add_argument("--provider", choices=("deepseek",))
        command.add_argument("--live", action="store_true")
    evaluate = commands.add_parser("evaluate", help="evaluate the frozen work orders")
    evaluate.add_argument("--suite", choices=("frozen", "m4-retest"), required=True)
    evaluate.add_argument("--provider", choices=("deepseek",))
    evaluate.add_argument("--out", type=Path, help="new run directory")
    evaluate.add_argument("--approval", type=Path, help="local human sign-off for the frozen retest and batch limits")
    mode = evaluate.add_mutually_exclusive_group()
    mode.add_argument("--live", action="store_true")
    mode.add_argument("--preflight", action="store_true", help="plan the entire batch without network or key")
    replay = commands.add_parser("replay", help="recompute a saved revision or evaluation offline")
    replay.add_argument("--run", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.command == "export":
        from .export import export_main

        return export_main(args.out)
    if args.command == "evaluate":
        if bool(args.provider) != (args.live or args.preflight):
            parser.error("--live and --preflight require --provider deepseek")
        if (args.out is None) != args.preflight:
            parser.error("--out is required for a run and omitted for --preflight")
        if args.approval is not None and not args.live:
            parser.error("--approval is available in live evaluation")
        from .evaluation.run import evaluate_main

        return evaluate_main(args)
    if args.command == "replay" and (args.run / "evaluation.json").is_file():
        from .evaluation.run import replay_main

        return replay_main(args.run)
    if args.command in ("review", "resume", "confirm", "replay"):
        from .dialog import dialog_main

        return dialog_main(args)
    if args.suite == "dialog":
        if args.snapshot is not None:
            parser.error("--snapshot is available in the core suite")
        from tests.legacy.test_m3_dialog import run_dialog

        return run_dialog()
    from tests.legacy.core_suite import run_core

    return run_core(args.snapshot) if args.snapshot is not None else run_core()


if __name__ == "__main__":
    raise SystemExit(main())
