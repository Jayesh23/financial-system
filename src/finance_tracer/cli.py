from __future__ import annotations

import argparse
from pathlib import Path

from finance_tracer.db import clear_db_entries, deduplicate_transactions, init_db_schema
from finance_tracer.pipeline import run_once, seed_demo_file, watch_loop
from finance_tracer.xml_to_csv import to_csv


def main() -> None:
    parser = argparse.ArgumentParser(description="Finance Tracer pipeline")
    subparsers = parser.add_subparsers(dest="command", required=True)

    subparsers.add_parser("init-db", help="Initialize Postgres schema")
    clear_db_parser = subparsers.add_parser("clear-db", help="Clear entries from Postgres database")
    clear_db_parser.add_argument(
        "--include-mappings",
        action="store_true",
        help="Also clear merchant_mappings table",
    )
    run_once_parser = subparsers.add_parser(
        "run-once",
        help="Process all files in incoming/ and Banks/**/*.csv",
    )
    run_once_parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Parse and write normalized CSV only (no DB, no archive)",
    )
    watch_parser = subparsers.add_parser(
        "watch",
        help="Watch incoming/ and Banks/**/*.csv for new files",
    )
    watch_parser.add_argument(
        "--dry-run",
        action="store_true",
        help="No DB; write normalized/ only; keep files in incoming/",
    )
    watch_parser.add_argument(
        "--skip-existing-on-start",
        action="store_true",
        help="Watch only newly added files after watcher starts",
    )
    subparsers.add_parser("seed-demo-file", help="Copy dummy statement into incoming/")
    subparsers.add_parser(
        "dedupe",
        help="Remove duplicate transactions in Postgres (same date, amount, normalized description)",
    )
    subparsers.add_parser(
        "serve",
        help="Start web UI (default http://127.0.0.1:5001; set FINANCE_TRACER_PORT)",
    )

    to_csv_parser = subparsers.add_parser(
        "xml-to-csv",
        help="Convert XML or Excel (.xls, .xlsx) to CSV",
    )
    to_csv_parser.add_argument(
        "input_file",
        type=str,
        help="Path to the .xml, .xls, or .xlsx file",
    )
    to_csv_parser.add_argument(
        "-o", "--output",
        type=str,
        default=None,
        help="Output CSV path (default: same name with .csv)",
    )
    to_csv_parser.add_argument(
        "--row-tag",
        type=str,
        default=None,
        help="For XML only: tag that wraps each row (e.g. record, row)",
    )
    to_csv_parser.add_argument(
        "--sheet",
        type=str,
        default="0",
        help="For Excel only: sheet name or 0-based index (default: 0)",
    )

    args = parser.parse_args()

    if args.command == "init-db":
        init_db_schema()
    elif args.command == "clear-db":
        clear_db_entries(include_mappings=getattr(args, "include_mappings", False))
        if getattr(args, "include_mappings", False):
            print("Cleared transactions and merchant mappings.")
        else:
            print("Cleared transactions.")
    elif args.command == "run-once":
        results = run_once(dry_run=getattr(args, "dry_run", False))
        for file_name, count in results:
            if getattr(args, "dry_run", False):
                print(f"{file_name}: {count} row(s) -> normalized/")
            else:
                print(f"{file_name}: inserted {count} new transaction(s)")
    elif args.command == "watch":
        watch_loop(
            dry_run=getattr(args, "dry_run", False),
            skip_existing_on_start=getattr(args, "skip_existing_on_start", False),
        )
    elif args.command == "seed-demo-file":
        path = seed_demo_file()
        print(path)
    elif args.command == "dedupe":
        n = deduplicate_transactions()
        print(f"Removed {n} duplicate transaction(s).")
    elif args.command == "serve":
        import runpy
        from pathlib import Path
        _root = Path(__file__).resolve().parents[2]
        runpy.run_path(str(_root / "web_app.py"), run_name="__main__")
    elif args.command == "xml-to-csv":
        sheet: str | int = args.sheet
        if sheet.isdigit():
            sheet = int(sheet)
        out = to_csv(
            Path(args.input_file),
            Path(args.output) if args.output else None,
            row_tag=args.row_tag,
            sheet_name=sheet,
        )
        print(out)


if __name__ == "__main__":
    main()

