"""Data layer for the web UI: Postgres or normalized CSVs."""
from __future__ import annotations

import csv
import io
import uuid
from collections import defaultdict
from pathlib import Path
from typing import Any

from finance_tracer.db import clear_db_entries, get_base_dir, get_connection


def db_available() -> bool:
    try:
        with get_connection() as conn:
            conn.close()
        return True
    except Exception:
        return False


def _row_to_txn(r: tuple[Any, ...]) -> dict[str, Any]:
    return {
        "id": r[0] or "",
        "date": str(r[1]) if r[1] else "",
        "description": r[2] or "",
        "merchant": r[3] or "",
        "category": r[4] or "",
        "amount": float(r[5]) if r[5] is not None else 0.0,
        "source_bank": r[6] or "",
        "raw_file": r[7] or "",
        "txn_type": r[8] or "expense",
        "account_mask": r[9] or "",
        "account_label": r[10] or "",
        "account_id": r[11] or "",
        "import_id": (r[12] or "") if len(r) > 12 else "",
    }


def get_transactions(
    *,
    date_from: str | None = None,
    date_to: str | None = None,
    category: str | None = None,
    source_bank: str | None = None,
    account_id: str | None = None,
    merchant_q: str | None = None,
    amount_min: float | None = None,
    amount_max: float | None = None,
    txn_type: str | None = None,
    exclude_transfers: bool = False,
    limit: int = 500,
) -> list[dict[str, Any]]:
    base = get_base_dir()
    if db_available():
        return _transactions_from_db(
            date_from=date_from,
            date_to=date_to,
            category=category,
            source_bank=source_bank,
            account_id=account_id,
            merchant_q=merchant_q,
            amount_min=amount_min,
            amount_max=amount_max,
            txn_type=txn_type,
            exclude_transfers=exclude_transfers,
            limit=limit,
        )
    return _transactions_from_csv(
        base,
        date_from=date_from,
        date_to=date_to,
        category=category,
        source_bank=source_bank,
        account_id=account_id,
        merchant_q=merchant_q,
        amount_min=amount_min,
        amount_max=amount_max,
        txn_type=txn_type,
        exclude_transfers=exclude_transfers,
        limit=limit,
    )


def _transactions_from_db(
    *,
    date_from: str | None,
    date_to: str | None,
    category: str | None,
    source_bank: str | None,
    account_id: str | None,
    merchant_q: str | None,
    amount_min: float | None,
    amount_max: float | None,
    txn_type: str | None,
    exclude_transfers: bool,
    limit: int,
) -> list[dict[str, Any]]:
    where = [
        "(%s::date IS NULL OR t.date >= %s)",
        "(%s::date IS NULL OR t.date <= %s)",
        "(%s::text IS NULL OR t.category = %s)",
        "(%s::text IS NULL OR t.source_bank = %s)",
        "(%s::uuid IS NULL OR t.account_id = %s)",
        "(%s::text IS NULL OR t.txn_type = %s)",
    ]
    params: list[Any] = [
        date_from,
        date_from,
        date_to,
        date_to,
        category,
        category,
        source_bank,
        source_bank,
        account_id,
        account_id,
        txn_type,
        txn_type,
    ]
    if merchant_q:
        where.append("(t.merchant ILIKE %s OR t.description ILIKE %s)")
        like = f"%{merchant_q}%"
        params.extend([like, like])
    if amount_min is not None:
        where.append("t.amount >= %s")
        params.append(amount_min)
    if amount_max is not None:
        where.append("t.amount <= %s")
        params.append(amount_max)
    if exclude_transfers:
        where.append("(t.txn_type IS NULL OR t.txn_type <> 'transfer')")

    sql = f"""
        SELECT t.id::text, t.date, t.description, t.merchant, t.category, t.amount,
               t.source_bank, t.raw_file, COALESCE(t.txn_type, 'expense'),
               COALESCE(t.account_mask, ''), COALESCE(a.label, ''), COALESCE(t.account_id::text, ''),
               COALESCE(t.import_id, '')
        FROM transactions t
        LEFT JOIN accounts a ON a.id = t.account_id
        WHERE {' AND '.join(where)}
        ORDER BY t.date DESC NULLS LAST, t.raw_file, t.description
        LIMIT %s
    """
    params.append(min(limit, 5000))
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            rows = cur.fetchall()
    return [_row_to_txn(r) for r in rows]


def _transactions_from_csv(
    base: Path,
    *,
    date_from: str | None,
    date_to: str | None,
    category: str | None,
    source_bank: str | None,
    account_id: str | None,
    merchant_q: str | None,
    amount_min: float | None,
    amount_max: float | None,
    txn_type: str | None,
    exclude_transfers: bool,
    limit: int,
) -> list[dict[str, Any]]:
    import pandas as pd

    normalized = base / "normalized"
    if not normalized.exists():
        return []
    out: list[dict[str, Any]] = []
    for path in sorted(normalized.glob("*_normalized.csv"), reverse=True):
        try:
            df = pd.read_csv(path, dtype=str, nrows=limit * 3)
        except Exception:
            continue
        if "date" not in df.columns or "amount" not in df.columns:
            continue
        df["amount"] = pd.to_numeric(df["amount"], errors="coerce").fillna(0)
        df["date"] = pd.to_datetime(df["date"], errors="coerce")
        df = df.dropna(subset=["date"])
        if date_from:
            df = df[df["date"] >= date_from]
        if date_to:
            df = df[df["date"] <= date_to]
        if category:
            df = df[df.get("category", pd.Series(dtype=str)).astype(str).str.strip() == category]
        if source_bank:
            df = df[df.get("source_bank", pd.Series(dtype=str)).astype(str).str.strip() == source_bank]
        if account_id:
            df = df[df.get("account_id", pd.Series(dtype=str)).astype(str).str.strip() == account_id]
        if merchant_q:
            mq = merchant_q.lower()
            desc = df.get("description", pd.Series([""] * len(df))).astype(str).str.lower()
            mer = df.get("merchant", pd.Series([""] * len(df))).astype(str).str.lower()
            df = df[desc.str.contains(mq, na=False) | mer.str.contains(mq, na=False)]
        if amount_min is not None:
            df = df[df["amount"] >= amount_min]
        if amount_max is not None:
            df = df[df["amount"] <= amount_max]
        if txn_type:
            df = df[df.get("txn_type", pd.Series(["expense"] * len(df))).astype(str).str.strip() == txn_type]
        if exclude_transfers:
            tt = df.get("txn_type", pd.Series(["expense"] * len(df))).astype(str).str.strip()
            df = df[tt != "transfer"]

        for _, row in df.iterrows():
            if len(out) >= min(limit, 5000):
                break
            out.append({
                "id": str(row.get("id", "")),
                "date": str(row.get("date", ""))[:10],
                "description": str(row.get("description", "")),
                "merchant": str(row.get("merchant", "")),
                "category": str(row.get("category", "Uncategorized")),
                "amount": float(row.get("amount", 0)),
                "source_bank": str(row.get("source_bank", "")),
                "raw_file": path.stem.replace("_normalized", ""),
                "txn_type": str(row.get("txn_type", "expense") or "expense"),
                "account_mask": str(row.get("account_mask", "")),
                "account_label": str(row.get("account_label", "")),
                "account_id": str(row.get("account_id", "")),
            })
        if len(out) >= min(limit, 5000):
            break
    return out[: min(limit, 5000)]


def get_summary(
    date_from: str | None = None,
    date_to: str | None = None,
    *,
    exclude_transfers: bool = False,
) -> list[dict[str, Any]]:
    base = get_base_dir()
    if db_available():
        return _summary_from_db(date_from, date_to, exclude_transfers=exclude_transfers)
    return _summary_from_csv(base, date_from, date_to, exclude_transfers=exclude_transfers)


def _summary_from_db(
    date_from: str | None,
    date_to: str | None,
    *,
    exclude_transfers: bool,
) -> list[dict[str, Any]]:
    xfer = " AND (txn_type IS NULL OR txn_type <> 'transfer') " if exclude_transfers else ""
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"""
                SELECT category, SUM(amount) AS total, COUNT(*) AS count
                FROM transactions
                WHERE 1=1 {xfer}
                  AND (%s::date IS NULL OR date >= %s)
                  AND (%s::date IS NULL OR date <= %s)
                GROUP BY category
                ORDER BY total ASC
                """,
                (date_from, date_from, date_to, date_to),
            )
            rows = cur.fetchall()
    return [
        {"category": r[0] or "Uncategorized", "total": float(r[1]) if r[1] else 0, "count": r[2]}
        for r in rows
    ]


def _summary_from_csv(
    base: Path,
    date_from: str | None,
    date_to: str | None,
    *,
    exclude_transfers: bool,
) -> list[dict[str, Any]]:
    import pandas as pd

    normalized = base / "normalized"
    if not normalized.exists():
        return []
    all_rows: list[dict[str, Any]] = []
    for path in normalized.glob("*_normalized.csv"):
        try:
            df = pd.read_csv(path, dtype=str)
        except Exception:
            continue
        if "date" not in df.columns or "amount" not in df.columns or "category" not in df.columns:
            continue
        df["amount"] = pd.to_numeric(df["amount"], errors="coerce").fillna(0)
        df["date"] = pd.to_datetime(df["date"], errors="coerce")
        df = df.dropna(subset=["date"])
        if date_from:
            df = df[df["date"] >= date_from]
        if date_to:
            df = df[df["date"] <= date_to]
        if exclude_transfers and "txn_type" in df.columns:
            df = df[df["txn_type"].astype(str).str.strip() != "transfer"]
        for _, row in df.iterrows():
            all_rows.append({
                "category": str(row.get("category", "Uncategorized")),
                "amount": float(row.get("amount", 0)),
            })
    if not all_rows:
        return []
    agg = (
        pd.DataFrame(all_rows)
        .groupby("category", as_index=False)
        .agg(total=("amount", "sum"), count=("amount", "count"))
    )
    agg = agg.sort_values("total")
    return agg.to_dict("records")


def get_categories() -> list[str]:
    base = get_base_dir()
    if db_available():
        try:
            with get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute("SELECT DISTINCT category FROM transactions ORDER BY category")
                    return [r[0] for r in cur.fetchall() if r[0]]
        except Exception:
            pass
    normalized = base / "normalized"
    cats: set[str] = set()
    if normalized.exists():
        import pandas as pd
        for path in normalized.glob("*_normalized.csv"):
            try:
                df = pd.read_csv(path, usecols=["category"], dtype=str)
                cats.update(df["category"].dropna().astype(str).str.strip())
            except Exception:
                continue
    return sorted(cats)


def get_accounts() -> list[dict[str, Any]]:
    if not db_available():
        return []
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id::text, bank, account_type, label, COALESCE(mask_last4, '')
                FROM accounts ORDER BY bank, account_type, label
                """
            )
            rows = cur.fetchall()
    return [
        {
            "id": r[0],
            "bank": r[1],
            "account_type": r[2],
            "label": r[3],
            "mask_last4": r[4],
        }
        for r in rows
    ]


def get_banks() -> list[str]:
    if not db_available():
        return []
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT DISTINCT source_bank FROM transactions WHERE source_bank IS NOT NULL ORDER BY 1")
            return [r[0] for r in cur.fetchall() if r[0]]


def aggregate_by_dimension(
    dimension: str,
    *,
    date_from: str | None = None,
    date_to: str | None = None,
    exclude_transfers: bool = False,
    kind: str = "expense",
) -> list[dict[str, Any]]:
    """dimension: category | merchant | month | account. kind: expense | income | all"""
    if not db_available():
        return []
    xfer = " AND (t.txn_type IS NULL OR t.txn_type <> 'transfer') " if exclude_transfers else ""
    amt_clause = ""
    if kind == "expense":
        amt_clause = " AND t.amount < 0 "
    elif kind == "income":
        amt_clause = " AND t.amount > 0 "

    if dimension == "category":
        expr = "t.category"
    elif dimension == "merchant":
        expr = "COALESCE(NULLIF(TRIM(t.merchant), ''), LEFT(t.description, 40))"
    elif dimension == "month":
        expr = "to_char(t.date, 'YYYY-MM')"
    elif dimension == "account":
        expr = "COALESCE(a.label, t.source_bank, '—')"
    else:
        return []

    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"""
                SELECT {expr} AS k, SUM(t.amount) AS total, COUNT(*) AS cnt
                FROM transactions t
                LEFT JOIN accounts a ON a.id = t.account_id
                WHERE t.date IS NOT NULL {xfer} {amt_clause}
                  AND (%s::date IS NULL OR t.date >= %s)
                  AND (%s::date IS NULL OR t.date <= %s)
                GROUP BY 1
                ORDER BY total ASC
                LIMIT 40
                """,
                (date_from, date_from, date_to, date_to),
            )
            rows = cur.fetchall()
    return [{"key": str(r[0] or "—"), "total": float(r[1]) if r[1] else 0, "count": r[2]} for r in rows]


def running_balance_by_account(
    *,
    date_from: str | None = None,
    date_to: str | None = None,
) -> list[dict[str, Any]]:
    """Cumulative sum of amount per account label (approximation without opening balance)."""
    if not db_available():
        return []
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT t.date::text, COALESCE(a.label, t.source_bank, '—') AS acct,
                       t.amount, t.description
                FROM transactions t
                LEFT JOIN accounts a ON a.id = t.account_id
                WHERE t.date IS NOT NULL
                  AND (%s::date IS NULL OR t.date >= %s)
                  AND (%s::date IS NULL OR t.date <= %s)
                ORDER BY acct, t.date, t.id
                """,
                (date_from, date_from, date_to, date_to),
            )
            rows = cur.fetchall()
    by_acct: dict[str, list[tuple[str, float]]] = defaultdict(list)
    for d, acct, amt, _desc in rows:
        by_acct[acct].append((d, float(amt or 0)))
    points: list[dict[str, Any]] = []
    for acct, series in by_acct.items():
        run = 0.0
        for d, amt in series:
            run += amt
            points.append({"date": d, "account": acct, "balance": run})
    return points


def export_transactions_csv(
    *,
    date_from: str | None = None,
    date_to: str | None = None,
    category: str | None = None,
    source_bank: str | None = None,
    account_id: str | None = None,
    merchant_q: str | None = None,
    amount_min: float | None = None,
    amount_max: float | None = None,
    exclude_transfers: bool = False,
    limit: int = 10000,
) -> str:
    rows = get_transactions(
        date_from=date_from,
        date_to=date_to,
        category=category,
        source_bank=source_bank,
        account_id=account_id,
        merchant_q=merchant_q,
        amount_min=amount_min,
        amount_max=amount_max,
        exclude_transfers=exclude_transfers,
        limit=limit,
    )
    buf = io.StringIO()
    fieldnames = [
        "import_id",
        "date",
        "description",
        "amount",
        "category",
        "source_bank",
        "merchant",
        "account_mask",
        "account_label",
        "account_id",
        "txn_type",
        "raw_file",
    ]
    w = csv.DictWriter(buf, fieldnames=fieldnames, extrasaction="ignore")
    w.writeheader()
    for r in rows:
        w.writerow({
            "import_id": r.get("import_id") or r.get("id", ""),
            "date": r.get("date", ""),
            "description": r.get("description", ""),
            "amount": r.get("amount", ""),
            "category": r.get("category", ""),
            "source_bank": r.get("source_bank", ""),
            "merchant": r.get("merchant", ""),
            "account_mask": r.get("account_mask", ""),
            "account_label": r.get("account_label", ""),
            "account_id": r.get("account_id", ""),
            "txn_type": r.get("txn_type", ""),
            "raw_file": r.get("raw_file", ""),
        })
    return buf.getvalue()


def find_duplicate_groups(limit: int = 50) -> list[dict[str, Any]]:
    if not db_available():
        return []
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT date, amount, COUNT(*) AS c,
                       array_agg(id::text ORDER BY id) AS ids,
                       array_agg(LEFT(description, 60) ORDER BY id) AS descs
                FROM transactions
                GROUP BY date, amount
                HAVING COUNT(*) > 1
                ORDER BY date DESC
                LIMIT %s
                """,
                (limit,),
            )
            rows = cur.fetchall()
    return [
        {
            "date": str(r[0]),
            "amount": float(r[1]),
            "count": r[2],
            "ids": r[3],
            "descriptions": r[4],
        }
        for r in rows
    ]


def recurring_merchant_summary(min_count: int = 3) -> list[dict[str, Any]]:
    if not db_available():
        return []
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT COALESCE(NULLIF(TRIM(merchant), ''), LEFT(description, 48)) AS m,
                       COUNT(*) AS c,
                       AVG(ABS(amount)) AS avg_amt,
                       MIN(date) AS first_d,
                       MAX(date) AS last_d
                FROM transactions
                WHERE amount < 0 AND (txn_type IS NULL OR txn_type <> 'transfer')
                GROUP BY 1
                HAVING COUNT(*) >= %s
                ORDER BY c DESC, last_d DESC
                LIMIT 40
                """,
                (min_count,),
            )
            rows = cur.fetchall()
    out: list[dict[str, Any]] = []
    for r in rows:
        m, cnt, avg_amt, fd, ld = r[0], r[1], r[2], r[3], r[4]
        span_days = (ld - fd).days if fd and ld else 0
        months = max(span_days / 30.0, 1.0)
        cadence = "monthly-ish" if span_days >= 45 else "frequent"
        avg_f = float(avg_amt or 0)
        out.append({
            "merchant": m,
            "count": cnt,
            "avg_spend": avg_f,
            "first_date": str(fd) if fd else "",
            "last_date": str(ld) if ld else "",
            "annualized_estimate": abs(avg_f) * 12 / months * min(cnt, max(months, 1)),
            "cadence_hint": cadence,
        })
    return out


def cashflow_forecast(
    *,
    months_back: int = 3,
    scenario: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if not db_available():
        return {"avg_monthly_income": 0, "avg_monthly_expense": 0, "projected_net": 0}
    scenario = scenario or {}
    inc_d = float(scenario.get("monthly_income_delta") or 0)
    exp_d = float(scenario.get("monthly_expense_delta") or 0)
    one_time = float(scenario.get("one_time_cash") or 0)
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT
                  COALESCE(SUM(CASE WHEN amount > 0 AND (txn_type IS NULL OR txn_type <> 'transfer')
                    THEN amount ELSE 0 END), 0) / GREATEST(%s, 1),
                  COALESCE(SUM(CASE WHEN amount < 0 AND (txn_type IS NULL OR txn_type <> 'transfer')
                    THEN -amount ELSE 0 END), 0) / GREATEST(%s, 1)
                FROM transactions
                WHERE date >= (CURRENT_DATE - (%s * INTERVAL '1 month'))::date
                """,
                (months_back, months_back, months_back),
            )
            row = cur.fetchone()
    avg_in = float(row[0] or 0) + inc_d
    avg_out = float(row[1] or 0) + exp_d
    return {
        "avg_monthly_income": avg_in,
        "avg_monthly_expense": avg_out,
        "projected_net": avg_in - avg_out,
        "one_time_adjustment": one_time,
        "months_sample": months_back,
    }


def list_budgets(year_month: str | None = None) -> list[dict[str, Any]]:
    if not db_available():
        return []
    with get_connection() as conn:
        with conn.cursor() as cur:
            if year_month:
                cur.execute(
                    """
                    SELECT b.id::text, b.year_month, b.category, b.account_id::text, b.amount_limit, b.rollover
                    FROM budgets b WHERE b.year_month = %s ORDER BY b.category
                    """,
                    (year_month,),
                )
            else:
                cur.execute(
                    """
                    SELECT b.id::text, b.year_month, b.category, b.account_id::text, b.amount_limit, b.rollover
                    FROM budgets b ORDER BY b.year_month DESC, b.category
                    """
                )
            rows = cur.fetchall()
    return [
        {
            "id": r[0],
            "year_month": r[1],
            "category": r[2],
            "account_id": r[3] or "",
            "amount_limit": float(r[4]) if r[4] else 0,
            "rollover": bool(r[5]),
        }
        for r in rows
    ]


def upsert_budget(
    *,
    year_month: str,
    category: str,
    amount_limit: float,
    account_id: str | None = None,
    rollover: bool = False,
) -> None:
    aid = account_id.strip() if account_id and str(account_id).strip() else None
    with get_connection() as conn:
        with conn.cursor() as cur:
            if aid:
                cur.execute(
                    "DELETE FROM budgets WHERE year_month = %s AND category = %s AND account_id = %s::uuid",
                    (year_month, category, aid),
                )
            else:
                cur.execute(
                    "DELETE FROM budgets WHERE year_month = %s AND category = %s AND account_id IS NULL",
                    (year_month, category),
                )
            cur.execute(
                """
                INSERT INTO budgets (year_month, category, account_id, amount_limit, rollover)
                VALUES (%s, %s, %s::uuid, %s, %s)
                """,
                (year_month, category, aid, amount_limit, rollover),
            )
        conn.commit()


def budget_status(year_month: str, *, exclude_transfers: bool = True) -> list[dict[str, Any]]:
    if not db_available():
        return []
    xfer = " AND (t.txn_type IS NULL OR t.txn_type <> 'transfer') " if exclude_transfers else ""
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"""
                SELECT b.id::text, b.category, b.amount_limit, b.rollover, b.account_id::text,
                       COALESCE(SUM(CASE WHEN t.amount < 0 THEN -t.amount ELSE 0 END), 0) AS spent
                FROM budgets b
                LEFT JOIN transactions t ON t.category = b.category
                  AND to_char(t.date, 'YYYY-MM') = b.year_month
                  AND (b.account_id IS NULL OR t.account_id = b.account_id)
                  {xfer.replace('txn_type', 't.txn_type')}
                WHERE b.year_month = %s
                GROUP BY b.id, b.category, b.amount_limit, b.rollover, b.account_id
                ORDER BY b.category
                """,
                (year_month,),
            )
            rows = cur.fetchall()
    result = []
    for r in rows:
        limit_amt = float(r[2] or 0)
        spent = float(r[5] or 0)
        result.append({
            "budget_id": r[0],
            "category": r[1],
            "amount_limit": limit_amt,
            "rollover": bool(r[3]),
            "account_id": r[4] or "",
            "spent": spent,
            "left": limit_amt - spent,
        })
    return result


def list_savings_goals() -> list[dict[str, Any]]:
    if not db_available():
        return []
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id::text, name, target_amount, target_date, linked_category, saved_amount
                FROM savings_goals ORDER BY created_at DESC
                """
            )
            rows = cur.fetchall()
    return [
        {
            "id": r[0],
            "name": r[1],
            "target_amount": float(r[2]) if r[2] else 0,
            "target_date": str(r[3]) if r[3] else "",
            "linked_category": r[4] or "",
            "saved_amount": float(r[5]) if r[5] else 0,
            "progress_pct": min(100.0, (float(r[5] or 0) / float(r[2] or 1)) * 100) if r[2] else 0,
        }
        for r in rows
    ]


def create_savings_goal(
    *,
    name: str,
    target_amount: float,
    target_date: str | None = None,
    linked_category: str | None = None,
) -> str:
    gid = str(uuid.uuid4())
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO savings_goals (id, name, target_amount, target_date, linked_category)
                VALUES (%s, %s, %s, %s, %s)
                """,
                (gid, name, target_amount, target_date or None, linked_category or None),
            )
        conn.commit()
    return gid


def update_goal_saved(goal_id: str, saved_amount: float) -> None:
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE savings_goals SET saved_amount = %s WHERE id = %s::uuid",
                (saved_amount, goal_id),
            )
        conn.commit()


def list_loans() -> list[dict[str, Any]]:
    if not db_available():
        return []
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id::text, counterparty, direction, amount, note, txn_date
                FROM loan_ledger ORDER BY txn_date DESC, id DESC LIMIT 200
                """
            )
            rows = cur.fetchall()
    return [
        {
            "id": r[0],
            "counterparty": r[1],
            "direction": r[2],
            "amount": float(r[3]) if r[3] else 0,
            "note": r[4] or "",
            "date": str(r[5]) if r[5] else "",
        }
        for r in rows
    ]


def loan_balances() -> list[dict[str, Any]]:
    if not db_available():
        return []
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT counterparty,
                  SUM(CASE WHEN direction = 'lent' THEN amount ELSE 0 END) AS lent,
                  SUM(CASE WHEN direction = 'borrowed' THEN amount ELSE 0 END) AS borrowed
                FROM loan_ledger
                GROUP BY counterparty
                ORDER BY counterparty
                """
            )
            rows = cur.fetchall()
    return [
        {
            "counterparty": r[0],
            "net_you_are_owed": float(r[1] or 0) - float(r[2] or 0),
            "total_lent": float(r[1] or 0),
            "total_borrowed": float(r[2] or 0),
        }
        for r in rows
    ]


def add_loan_entry(
    *,
    counterparty: str,
    direction: str,
    amount: float,
    note: str | None = None,
    txn_date: str | None = None,
) -> str:
    if direction not in ("lent", "borrowed"):
        raise ValueError("direction must be lent or borrowed")
    lid = str(uuid.uuid4())
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO loan_ledger (id, counterparty, direction, amount, note, txn_date)
                VALUES (%s, %s, %s, %s, %s, COALESCE(%s::date, CURRENT_DATE))
                """,
                (lid, counterparty.strip(), direction, amount, note or None, txn_date or None),
            )
        conn.commit()
    return lid


def list_scenarios() -> list[dict[str, Any]]:
    if not db_available():
        return []
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id::text, name, monthly_income_delta, monthly_expense_delta, one_time_cash
                FROM scenarios ORDER BY created_at DESC
                """
            )
            rows = cur.fetchall()
    return [
        {
            "id": r[0],
            "name": r[1],
            "monthly_income_delta": float(r[2] or 0),
            "monthly_expense_delta": float(r[3] or 0),
            "one_time_cash": float(r[4] or 0),
        }
        for r in rows
    ]


def create_scenario(
    *,
    name: str,
    monthly_income_delta: float = 0,
    monthly_expense_delta: float = 0,
    one_time_cash: float = 0,
) -> str:
    sid = str(uuid.uuid4())
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO scenarios (id, name, monthly_income_delta, monthly_expense_delta, one_time_cash)
                VALUES (%s, %s, %s, %s, %s)
                """,
                (sid, name, monthly_income_delta, monthly_expense_delta, one_time_cash),
            )
        conn.commit()
    return sid


def clear_entries(include_mappings: bool = False) -> dict[str, object]:
    base = get_base_dir()
    if db_available():
        clear_db_entries(include_mappings=include_mappings)
        return {"mode": "db", "deleted_files": 0, "include_mappings": include_mappings}

    normalized = base / "normalized"
    deleted = 0
    if normalized.exists():
        for path in normalized.glob("*_normalized.csv"):
            try:
                path.unlink()
                deleted += 1
            except Exception:
                continue
    return {"mode": "local", "deleted_files": deleted, "include_mappings": False}
