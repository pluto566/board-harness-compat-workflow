"""Command line entry point for the offline M1 regression suite."""

import argparse


def main():
    parser = argparse.ArgumentParser(prog="python -m harness")
    commands = parser.add_subparsers(dest="command", required=True)
    regress = commands.add_parser("regress", help="run offline regression")
    regress.add_argument("--suite", choices=("core",), required=True)
    parser.parse_args()
    from tests.core_suite import run_core

    return run_core()


if __name__ == "__main__":
    raise SystemExit(main())
