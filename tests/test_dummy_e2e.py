from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest

psycopg2 = pytest.importorskip("psycopg2")

from finance_tracer.db import get_connection, init_db_schema
from finance_tracer.pipeline import run_once


@pytest.mark.integration
def test_dummy_statement_end_to_end(tmp_path: Path):
    if not os.environ.get("PGHOST"):
        pytest.skip("Set Postgres env vars to run the integration test.")

    root = tmp_path
    for name in ("incoming", "archive", "normalized"):
        (root / name).mkdir()

    for file_name in ("bank-config.json", "manual_mappings.csv", "schema.sql", "schema_migrations.sql"):
        shutil.copy2(Path.cwd() / file_name, root / file_name)

    fixture = Path.cwd() / "tests" / "fixtures" / "SBI_dummy_statement.csv"
    shutil.copy2(fixture, root / "incoming" / fixture.name)

    os.environ["FINANCE_TRACER_BASE_DIR"] = str(root)
    init_db_schema()

    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("TRUNCATE TABLE accounts CASCADE")
            cur.execute("TRUNCATE TABLE merchant_mappings RESTART IDENTITY")
        conn.commit()

    results = run_once()
    assert results == [("SBI_dummy_statement.csv", 4)]

    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT description, category, amount FROM transactions ORDER BY date")
            rows = cur.fetchall()

    assert len(rows) == 4
    assert rows[0][1] == "Food:Delivery"
    assert rows[2][1].startswith("Grocery")
    assert Path(root / "normalized" / "SBI_dummy_statement_normalized.csv").exists()
    assert Path(root / "archive" / "SBI_dummy_statement.csv").exists()
