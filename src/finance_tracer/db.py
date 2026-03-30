from __future__ import annotations

import os
from pathlib import Path

def get_base_dir() -> Path:
    return Path(os.environ.get("FINANCE_TRACER_BASE_DIR", Path(__file__).resolve().parents[2]))


def get_ui_port() -> int:
    """HTTP port for the expenses web UI (default 5001 — macOS often uses 5000 for AirPlay)."""
    raw = os.environ.get("FINANCE_TRACER_PORT", "5001")
    try:
        port = int(raw)
    except ValueError:
        return 5001
    return max(1, min(65535, port))


def get_ui_bind_host() -> str:
    """Host to bind the web UI (127.0.0.1 = local only). Set FINANCE_TRACER_BIND=0.0.0.0 for LAN access."""
    return os.environ.get("FINANCE_TRACER_BIND", "127.0.0.1").strip() or "127.0.0.1"


def pick_ui_listen_port() -> tuple[str, int]:
    """
    Pick a TCP port that is free right now, starting at FINANCE_TRACER_PORT / 5001.
    Returns (bind_host, port).
    """
    import socket

    host = get_ui_bind_host()
    preferred = get_ui_port()

    for delta in range(60):
        port = preferred + delta
        if port > 65535:
            break
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind((host, port))
        except OSError:
            sock.close()
            continue
        sock.close()
        return host, port

    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind((host, 0))
    port = int(sock.getsockname()[1])
    sock.close()
    return host, port


def get_ui_urls(host: str, port: int) -> list[str]:
    """URLs to try in the browser (127.0.0.1 vs localhost fixes some Chrome/macOS quirks)."""
    if host in ("0.0.0.0", "::"):
        return [f"http://127.0.0.1:{port}", f"http://localhost:{port}"]
    if host == "127.0.0.1":
        return [f"http://127.0.0.1:{port}", f"http://localhost:{port}"]
    return [f"http://{host}:{port}"]


def get_db_config() -> dict[str, str]:
    return {
        "host": os.environ.get("PGHOST", "localhost"),
        "port": os.environ.get("PGPORT", "5432"),
        "dbname": os.environ.get("PGDATABASE", "expense_db"),
        "user": os.environ.get("PGUSER", "expense"),
        "password": os.environ.get("PGPASSWORD", "expensepass"),
    }


def get_connection():
    import psycopg2

    return psycopg2.connect(**get_db_config())


def init_db_schema() -> None:
    base = get_base_dir()
    schema_path = base / "schema.sql"
    sql = schema_path.read_text(encoding="utf-8")
    mig_path = base / "schema_migrations.sql"
    mig_sql = mig_path.read_text(encoding="utf-8") if mig_path.exists() else ""
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(sql)
            if mig_sql.strip():
                cur.execute(mig_sql)
        conn.commit()


def deduplicate_transactions() -> int:
    """
    Remove duplicate rows in Postgres: same calendar date, amount, and normalized
    description (alphanumeric-only, collapsed spaces). Keeps the oldest row by
    created_at, then id.
    """
    sql = """
    WITH ranked AS (
      SELECT id,
        row_number() OVER (
          PARTITION BY date,
                       amount,
                       trim(regexp_replace(
                         regexp_replace(upper(coalesce(description, '')), '[^A-Z0-9]+', ' ', 'g'),
                         '[[:space:]]+', ' ', 'g'
                       ))
          ORDER BY created_at ASC NULLS LAST, id::text ASC
        ) AS rn
      FROM transactions
    )
    DELETE FROM transactions t
    USING ranked r
    WHERE t.id = r.id AND r.rn > 1
    """
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(sql)
            n = cur.rowcount
        conn.commit()
    return n


def clear_db_entries(*, include_mappings: bool = False) -> None:
    """Delete transactions (and optionally merchant mappings) from Postgres."""
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("TRUNCATE TABLE savings_goals, loan_ledger, scenarios RESTART IDENTITY")
            cur.execute("TRUNCATE TABLE accounts CASCADE")
            if include_mappings:
                cur.execute("TRUNCATE TABLE merchant_mappings RESTART IDENTITY")
        conn.commit()
