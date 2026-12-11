"""Kommandozeilenzugriff auf den Projektarbeitsbereich."""

import argparse
import os
from pathlib import Path

from .storage import initialize_workspace


def main() -> None:
    parser = argparse.ArgumentParser(prog="f1-strategy")
    commands = parser.add_subparsers(dest="command", required=True)
    init = commands.add_parser("init", help="Lokalen Arbeitsbereich initialisieren")
    init.add_argument(
        "--workspace",
        type=Path,
        default=os.environ.get("F1_WORKSPACE") or "workspace",
        help="Speicherort (Standard: F1_WORKSPACE oder ./workspace)",
    )
    args = parser.parse_args()
    database = initialize_workspace(args.workspace.expanduser().resolve())
    print(f"Arbeitsbereich bereit: {database.parent}")


if __name__ == "__main__":
    main()
