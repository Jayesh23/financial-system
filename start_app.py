#!/usr/bin/env python3
"""
Start Finance Tracer: Postgres (if available) + init + web UI + watch.

Usage:
  python start_app.py              # start UI + watcher (no initial CSV auto-load)
  python start_app.py once         # process once then exit
  python start_app.py --clear-db   # clear DB transactions before processing
  python start_app.py --local      # force local mode (normalized/ only, no Postgres)
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

_root = Path(__file__).resolve().parent
_src = _root / "src"
if str(_root) not in sys.path:
    sys.path.insert(0, str(_root))
if _src.exists() and str(_src) not in sys.path:
    sys.path.insert(0, str(_src))


def docker_available() -> bool:
    try:
        subprocess.run(
            ["docker", "info"],
            capture_output=True,
            check=True,
            timeout=5,
        )
        return True
    except (FileNotFoundError, subprocess.CalledProcessError, subprocess.TimeoutExpired):
        return False


def start_postgres() -> bool:
    if not docker_available():
        return False
    print("Starting Postgres (Docker Compose)...")
    try:
        subprocess.run(
            ["docker", "compose", "up", "-d", "postgres"],
            cwd=_root,
            check=True,
        )
    except subprocess.CalledProcessError as e:
        print(f"Could not start Postgres: {e}")
        return False
    print("Waiting for Postgres...")
    for _ in range(45):
        try:
            from finance_tracer.db import get_connection

            with get_connection() as conn:
                conn.close()
            print("Postgres is ready.\n")
            return True
        except Exception:
            time.sleep(1)
    print("Postgres did not become ready in time.")
    return False


def wait_for_postgres() -> bool:
    try:
        from finance_tracer.db import get_connection

        with get_connection() as conn:
            conn.close()
        return True
    except Exception:
        return False


def main() -> None:
    ap = argparse.ArgumentParser(description="Start Finance Tracer")
    ap.add_argument(
        "mode",
        nargs="?",
        default="watch",
        choices=("watch", "once"),
        help="watch (default) or once",
    )
    ap.add_argument(
        "--local",
        action="store_true",
        help="Skip Postgres; write normalized CSVs only (manual_mappings.csv for categories)",
    )
    ap.add_argument(
        "--clear-db",
        action="store_true",
        help="Clear existing DB transactions before processing (DB mode only)",
    )
    args = ap.parse_args()

    print("Finance Tracer — starting\n")

    use_db = not args.local
    if use_db and not wait_for_postgres():
        if start_postgres():
            pass
        use_db = wait_for_postgres()

    if not use_db:
        print(
            "Local mode (no Postgres): outputs go to normalized/; files stay in incoming/.\n"
            "  For full DB mode:  docker compose up -d postgres  then run again.\n"
        )
        from finance_tracer.pipeline import run_once, watch_loop
        if args.mode == "once":
            results = run_once(dry_run=True)
            for file_name, count in results:
                print(f"{file_name}: {count} row(s) -> normalized/")
            print("\nDone.")
            return
        _start_web_ui()
        print("\nWatching for newly added statements only (local mode, Ctrl+C to stop)...\n")
        watch_loop(dry_run=True, skip_existing_on_start=True)
        return

    from finance_tracer.cli import main as cli_main

    print("Initializing database schema...")
    sys.argv = ["start_app.py", "init-db"]
    try:
        cli_main()
    except Exception as e:
        print(f"init-db note: {e}")

    if args.clear_db:
        print("Clearing existing DB transactions...")
        sys.argv = ["start_app.py", "clear-db"]
        cli_main()

    if args.mode == "once":
        print("Processing files (once mode)...")
        sys.argv = ["start_app.py", "run-once"]
        cli_main()
        print("\nDone (once mode).")
        return

    _start_web_ui()
    print("\nWatching for newly added statements only (Ctrl+C to stop)...\n")
    sys.argv = ["start_app.py", "watch", "--skip-existing-on-start"]
    cli_main()


def _start_web_ui() -> None:
    """Run the expenses web UI in a background thread."""
    from finance_tracer.db import get_ui_urls, pick_ui_listen_port

    bind_host, port = pick_ui_listen_port()
    urls = get_ui_urls(bind_host, port)
    primary = urls[0]

    def run_flask():
        from web_app import app

        app.run(host=bind_host, port=port, debug=False, use_reloader=False, threaded=True)

    threading.Thread(target=run_flask, daemon=True).start()
    print(f"  Web UI (open this):  {primary}")
    if len(urls) > 1:
        print(f"  Alternate URL:       {urls[1]}")
    print("  Test:  curl -sS " + primary + "/api/status")
    print("  Tip:  Use http:// not https://")
    print("  Tip:  Avoid :5000 on macOS (often AirPlay). Set FINANCE_TRACER_PORT=5001")
    print("  Tip:  FINANCE_TRACER_NO_BROWSER=1 skips auto-opening the browser")

    if os.environ.get("FINANCE_TRACER_NO_BROWSER", "").strip() != "1":
        import time
        import webbrowser

        def _open_browser() -> None:
            time.sleep(0.5)
            webbrowser.open(primary)

        threading.Thread(target=_open_browser, daemon=True).start()


if __name__ == "__main__":
    main()
