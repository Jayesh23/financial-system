# Finance Tracer

Finance Tracer is a local Python project that ingests bank statements from `incoming/`, normalizes them, categorizes spend, stores transactions in Postgres, and archives processed files.

## What it does

- Watches or processes `CSV` / `XLS` / `XLSX` statement files.
- Detects bank formats using `bank-config.json`.
- Canonicalizes rows into a shared transaction shape.
- Categorizes transactions using seeded merchant mappings and fallback heuristics.
- Deduplicates imports with `import_id` = hash of **account + date + amount + normalized narration**, so re-uploading the same statement file (including `upload_<timestamp>_…` names) does not insert duplicate rows (`ON CONFLICT DO NOTHING`).
- Resolves **accounts** from path/filename (`DEBIT` / `CREDIT`, `BilledStatements`, etc.) and stores `account_id`, `txn_type` (income / expense / transfer), and `account_mask`.
- Writes normalized CSV output to `normalized/` (includes `account_label`, `txn_type`, etc.).
- Stores transactions in local Postgres using `psycopg2`.
- **`schema_migrations.sql`** is applied automatically after `schema.sql` on `init-db` (accounts, budgets, goals, loans, scenarios).

## Start the app

From the project root:

```bash
python start_app.py              # Postgres if available; else local mode + web UI at :5001
python start_app.py once         # process once then exit (no UI)
python start_app.py --local      # always skip Postgres (CSV output only)
./start.sh                       # same as start_app.py
```

When running in **watch** mode, the expenses web UI starts automatically at **http://127.0.0.1:5001** (port **5000** is often taken by macOS AirPlay). Override with `FINANCE_TRACER_PORT`.

**Local mode** (no Postgres): writes `normalized/*_normalized.csv`, keeps files in `incoming/`, uses `manual_mappings.csv` for categories. **DB mode**: start Postgres first (`docker compose up -d postgres`) for inserts + archive.

## Quick Start

1. Create a virtual environment and install dependencies:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
pip install -e .
```

To run without installing the package, use the runner script from the project root: `python run.py <command> ...` (e.g. `python run.py xml-to-csv file.xls -o out.csv`). Or set `PYTHONPATH=src` and run `python -m finance_tracer.cli ...`.

2. Start Postgres:

```bash
docker compose up -d postgres
```

3. Initialize the schema:

```bash
python -m finance_tracer.cli init-db
```

4. Process the dummy statement:

```bash
cp tests/fixtures/SBI_dummy_statement.csv incoming/
python -m finance_tracer.cli run-once
```

5. Run tests:

```bash
pytest
```

## Commands

Run with `python run.py <command> ...` (or `python -m finance_tracer.cli ...` if the package is installed):

- `python run.py init-db`
- `python run.py dedupe` — delete duplicate Postgres rows (same date, amount, normalized description; keeps oldest `created_at`)
- `python run.py run-once`
- `python run.py watch`
- `python run.py seed-demo-file`
- `python run.py xml-to-csv <file.xml|file.xls|file.xlsx> [-o output.csv]`
- `python run.py serve` — start web UI at http://127.0.0.1:5001: transactions (filters by bank, account, category, merchant, amount, type; hide transfers in summary), **export CSV**, statement upload + **canonical CSV import** (DB), charts (spend/income by category, merchants, counts by month, running balance), **budgets** with left-to-spend, **savings goals**, **loan ledger**, **what-if scenarios** + cashflow forecast, duplicate groups and recurring-merchant hints (DB features require Postgres; local mode keeps table + basic charts from CSVs)

**Re-init DB** after pulling updates: run `python -m finance_tracer.cli init-db` again so `schema_migrations.sql` runs (idempotent).

## Environment variables

Copy `.env.example` to `.env` if you want to manage local overrides:

- `PGHOST`
- `PGPORT`
- `PGDATABASE`
- `PGUSER`
- `PGPASSWORD`
- `FINANCE_TRACER_BASE_DIR`
- `FINANCE_TRACER_PORT` — web UI port (default `5001`; avoid `5000` on macOS — AirPlay)
- `FINANCE_TRACER_BIND` — bind address (default `127.0.0.1`; use `0.0.0.0` for LAN)
- `FINANCE_TRACER_NO_BROWSER=1` — don’t auto-open a browser when using `start_app.py`

