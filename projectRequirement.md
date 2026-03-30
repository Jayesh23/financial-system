# Finance Tracer — Project specification

Local personal finance app: ingest bank statements (SBI, HDFC, Axis — savings and credit card), normalize and categorize transactions, store in Postgres, explore via a web UI with filters, import/export, and charts. Advanced features cover budgets, recurring spend, transfers, informal loans, goals, and longer-term planning.

---

## 1. Goals

- **Single source of truth** for transactions across banks and account types.
- **Consistent schema** after ingestion (one row shape for all sources).
- **Categorization** aligned to a standard taxonomy, with merchant rules and learning from corrections.
- **Web UI** for discovery, reporting, and light data entry (imports, recategorization).
- **Privacy-first**: local Postgres, optional CSV-only mode without DB.

---

## 2. Functional requirements

### 2.1 Ingestion and storage

| ID | Requirement | Notes |
|----|----------------|-------|
| I1 | Ingest statements into a database | Postgres when available; normalized CSV fallback in local mode |
| I2 | Support distinct statement formats per bank and per account type (savings vs credit card) | Driven by `bank-config.json` + path/filename hints |
| I3 | Normalize to a standard transaction shape | `pipeline.py` canonical columns: date, description, amount, source_bank, category, merchant, etc. |
| I4 | Categorize using a standard category set | `merchant_mappings` / `manual_mappings.csv` + heuristics |
| I5 | Deduplicate imports | Stable `import_id` fingerprint per file row; optional fuzzy duplicate review (future) |

### 2.2 Web interface

| ID | Requirement | Status in codebase |
|----|----------------|-------------------|
| U1 | View transactions in a table | `templates/expenses.html`, `/api/transactions` |
| U2 | Filter by bank, account, date, category, merchant, amount | Partial: date + category today; extend API and UI |
| U3 | Export transactions to CSV | To add: dedicated export endpoint |
| U4 | Import from canonical CSV | To add: upsert by import_id or explicit columns |
| U5 | Import from bank statement file | `/api/upload-csv` + `incoming/` + `process_file` |
| U6 | Charts: spending by category, merchant, date | Partial: category summary + Chart.js |
| U7 | Charts: income by category, merchant, date | Needs explicit income vs expense split in queries |
| U8 | Charts: balance by account over time | Needs running balance per account from statements or derived rules |
| U9 | Charts: transaction counts / totals by account and time | Extend aggregates in `web_data.py` |

### 2.3 Merchant → category mapping (seed rules)

| Merchants (tokens) | Category |
|--------------------|----------|
| Zepto, Blinkit, Eternal | Groceries |
| Zomato, Swiggy | Food |
| Amazon, Flipkart | Shopping |
| Reliance, Jio | Telecom |
| Bajaj, Hero | Vehicles |
| HDFC, SBI, Axis (as payees) | Banking |

### 2.4 Planning and advanced features

| ID | Feature | Description |
|----|---------|-------------|
| P1 | Monthly budgets | Per category and optionally per account; optional rollover; “left to spend” |
| P2 | Forecasting | From recurring patterns (rent, subscriptions) and simple cash-flow projection |
| P3 | What-if scenarios | Salary change, large purchase — computed views without mutating real transactions |
| P4 | Recurring detection | Same merchant, similar amount, ~monthly cadence |
| P5 | Subscription ledger | Next charge date, annualized cost, cancel candidates |
| P6 | Internal transfers | Between own accounts; exclude from spend/income or tag as transfer |
| P7 | Duplicate detection | Beyond import fingerprint: same date/amount/description across files |
| P8 | Borrowing and lending | Informal loans / IOU ledger and balances |
| P9 | Savings goals | Targets, progress, optional links to categories or accounts |
| P10 | Investment tracking | Positions and/or investment transactions (often a separate module) |
| P11 | Tax tracking | Tags or labels for tax-relevant transactions; export for filing help |
| P12 | Reporting and analysis | Period comparisons, summaries, exports (PDF/Excel optional) |
| P13 | Modeling and optimization | Scenario comparison, simple “what maximizes savings” style helpers — keep scope explicit |

---

## 3. Current architecture (repository)

| Component | Role |
|-----------|------|
| `bank-config.json` | Bank detection (`file_patterns`) and column mappings for CSV/XLS |
| `src/finance_tracer/pipeline.py` | Parse → canonicalize → categorize → `import_id` → DB insert / normalized CSV |
| `schema.sql` | `transactions`, `merchant_mappings` (unused columns today: `account_mask`, `subcategory`, `tags`, etc.) |
| `src/finance_tracer/db.py` | Connection, `init_db_schema`, UI port helpers |
| `src/finance_tracer/web_data.py` | Read path: Postgres or merged `normalized/*_normalized.csv` |
| `web_app.py` | Flask routes: transactions, summary, categories, upload, clear |
| `templates/expenses.html` | Table, filters, charts, upload |
| `start_app.py` / `README.md` | Run modes: watch, once, local vs Postgres |

**Data flow:** Statement file → `incoming/` or `Banks/**` → `process_file` → normalized row → `transactions` (or CSV only) → web API → UI.

---

## 4. Target data model (evolution)

**Near term**

- **`accounts`**: `id`, `bank`, `type` (savings | credit_card), `label`, `mask_last4`, optional `currency`.
- **`transactions`**: add `account_id` (FK); populate `account_mask`, `posted_date`, `subcategory`, `tags` where available; add `txn_type` (`expense` | `income` | `transfer` | …).

**Medium term**

- **`budgets`**: month, category, optional `account_id`, amount, rollover flag.
- **`recurring_patterns` / `subscriptions`**: derived or user-confirmed recurring charges.

**Longer term**

- **`person_ledger` / `loans`** for borrow/lend; **`savings_goals`**; **`investment_*`**; **`tax_tags`** or JSON tags convention.

---

## 5. Implementation phases

### Phase 1 — Accounts and richer exploration

- Introduce `accounts` and link transactions from path/filename rules in `bank-config.json`.
- Extend `/api/transactions` and UI: bank, account, merchant text search, min/max amount.
- Canonical CSV import/export endpoints.

### Phase 2 — Transfers and data quality

- Rules for internal transfers; optional exclusion from “spend” charts.
- Duplicate review UI (fuzzy match on date + amount + normalized description).

### Phase 3 — Budgets and goals

- `budgets` table + “left to spend” and optional rollover.
- `savings_goals` + progress from categorized spend/savings.

### Phase 4 — Recurring and cash flow

- Job or on-demand analysis for recurring charges; subscription summary view.
- Simple forecast: baseline + recurring + optional user overrides.

### Phase 5 — What-if and reporting

- Scenario layer (no fake rows in `transactions`, or `scenario_id` sandbox).
- Tax tags, investment module, and formal reports as separate milestones.

---

## 6. Non-functional requirements

- **Idempotent imports**: Re-uploading the same statement should not duplicate rows (`ON CONFLICT (import_id) DO NOTHING`).
- **Auditability**: Keep `raw_file` and original description; normalized CSV in `normalized/` as backup.
- **Local security**: Default bind `127.0.0.1`; document LAN bind if needed.
- **Tests**: Extend `pytest` for new parsers, dedupe, and API filters.

---

## 7. Open decisions

- Single-user vs household (split expenses, multi-profile).
- Whether balance-over-time requires **opening balance** per account or only CC/savings rows that include balance columns.
- Investment and tax depth (manual CSV vs broker formats).

---

## 8. References

- Runbook: `README.md`
- Environment: `.env.example`
