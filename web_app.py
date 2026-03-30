#!/usr/bin/env python3
"""Web UI to view expenses. Run: python web_app.py"""
from __future__ import annotations

import sys
import time
from pathlib import Path

_root = Path(__file__).resolve().parent
_src = _root / "src"
if _src.exists() and str(_src) not in sys.path:
    sys.path.insert(0, str(_src))

from flask import Flask, jsonify, render_template, request, Response
from werkzeug.utils import secure_filename

from finance_tracer.db import deduplicate_transactions, get_connection, get_ui_urls, pick_ui_listen_port
from finance_tracer.pipeline import (
    get_paths,
    import_canonical_csv_file,
    load_bank_config,
    load_merchant_mappings,
    load_merchant_mappings_from_csv,
    process_file,
)
from finance_tracer.web_data import (
    add_loan_entry,
    aggregate_by_dimension,
    budget_status,
    cashflow_forecast,
    clear_entries,
    create_savings_goal,
    create_scenario,
    db_available,
    export_transactions_csv,
    find_duplicate_groups,
    get_accounts,
    get_banks,
    get_categories,
    get_summary,
    get_transactions,
    list_budgets,
    list_loans,
    list_savings_goals,
    list_scenarios,
    loan_balances,
    recurring_merchant_summary,
    running_balance_by_account,
    upsert_budget,
    update_goal_saved,
)

app = Flask(__name__, template_folder=str(_root / "templates"))


def _filter_args():
    date_from = request.args.get("from") or None
    date_to = request.args.get("to") or None
    category = request.args.get("category") or None
    source_bank = request.args.get("bank") or None
    account_id = request.args.get("account_id") or None
    merchant_q = request.args.get("merchant") or None
    txn_type = request.args.get("txn_type") or None
    exclude_transfers = request.args.get("exclude_transfers", "").lower() in ("1", "true", "yes")
    amount_min = request.args.get("amount_min")
    amount_max = request.args.get("amount_max")
    try:
        limit = min(int(request.args.get("limit", 500)), 5000)
    except ValueError:
        limit = 500
    amn = float(amount_min) if amount_min not in (None, "") else None
    amx = float(amount_max) if amount_max not in (None, "") else None
    return {
        "date_from": date_from,
        "date_to": date_to,
        "category": category,
        "source_bank": source_bank,
        "account_id": account_id,
        "merchant_q": merchant_q,
        "amount_min": amn,
        "amount_max": amx,
        "txn_type": txn_type,
        "exclude_transfers": exclude_transfers,
        "limit": limit,
    }


@app.route("/")
def index():
    return render_template("expenses.html")


@app.route("/api/transactions")
def api_transactions():
    fa = _filter_args()
    rows = get_transactions(**fa)
    return jsonify(rows)


@app.route("/api/summary")
def api_summary():
    date_from = request.args.get("from") or None
    date_to = request.args.get("to") or None
    exclude_transfers = request.args.get("exclude_transfers", "").lower() in ("1", "true", "yes")
    rows = get_summary(
        date_from,
        date_to,
        exclude_transfers=exclude_transfers,
    )
    return jsonify(rows)


@app.route("/api/categories")
def api_categories():
    return jsonify(get_categories())


@app.route("/api/accounts")
def api_accounts():
    return jsonify(get_accounts())


@app.route("/api/banks")
def api_banks():
    return jsonify(get_banks())


@app.route("/api/aggregate")
def api_aggregate():
    dim = request.args.get("dimension", "category")
    kind = request.args.get("kind", "expense")
    date_from = request.args.get("from") or None
    date_to = request.args.get("to") or None
    exclude_transfers = request.args.get("exclude_transfers", "").lower() in ("1", "true", "yes")
    rows = aggregate_by_dimension(
        dim,
        date_from=date_from,
        date_to=date_to,
        exclude_transfers=exclude_transfers,
        kind=kind,
    )
    return jsonify(rows)


@app.route("/api/balance-series")
def api_balance_series():
    date_from = request.args.get("from") or None
    date_to = request.args.get("to") or None
    return jsonify(running_balance_by_account(date_from=date_from, date_to=date_to))


@app.route("/api/dedupe", methods=["POST"])
def api_dedupe():
    """Remove duplicate transactions (same date, amount, normalized description). Keeps oldest."""
    if not db_available():
        return jsonify({"ok": False, "error": "Database required"}), 400
    try:
        removed = deduplicate_transactions()
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 400
    return jsonify({"ok": True, "removed": removed})


@app.route("/api/duplicates")
def api_duplicates():
    try:
        lim = min(int(request.args.get("limit", 50)), 200)
    except ValueError:
        lim = 50
    return jsonify(find_duplicate_groups(limit=lim))


@app.route("/api/recurring")
def api_recurring():
    try:
        mc = int(request.args.get("min_count", 3))
    except ValueError:
        mc = 3
    return jsonify(recurring_merchant_summary(min_count=max(2, mc)))


@app.route("/api/forecast")
def api_forecast():
    try:
        mb = int(request.args.get("months_back", 3))
    except ValueError:
        mb = 3
    scenario_id = request.args.get("scenario_id")
    scenario = None
    if scenario_id and db_available():
        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT monthly_income_delta, monthly_expense_delta, one_time_cash
                    FROM scenarios WHERE id = %s::uuid
                    """,
                    (scenario_id,),
                )
                r = cur.fetchone()
        if r:
            scenario = {
                "monthly_income_delta": float(r[0] or 0),
                "monthly_expense_delta": float(r[1] or 0),
                "one_time_cash": float(r[2] or 0),
            }
    return jsonify(cashflow_forecast(months_back=max(1, mb), scenario=scenario))


@app.route("/api/budgets", methods=["GET", "POST"])
def api_budgets():
    if request.method == "GET":
        ym = request.args.get("month")
        return jsonify(list_budgets(year_month=ym))
    if not db_available():
        return jsonify({"ok": False, "error": "Database required"}), 400
    data = request.get_json(silent=True) or {}
    try:
        upsert_budget(
            year_month=str(data.get("year_month", "")).strip(),
            category=str(data.get("category", "")).strip(),
            amount_limit=float(data.get("amount_limit", 0)),
            account_id=(str(data.get("account_id")).strip() or None) if data.get("account_id") else None,
            rollover=bool(data.get("rollover")),
        )
    except (TypeError, ValueError) as e:
        return jsonify({"ok": False, "error": str(e)}), 400
    return jsonify({"ok": True})


@app.route("/api/budgets/status")
def api_budgets_status():
    ym = request.args.get("month") or ""
    if not ym:
        return jsonify({"ok": False, "error": "month=YYYY-MM required"}), 400
    exclude = request.args.get("exclude_transfers", "1").lower() not in ("0", "false", "no")
    return jsonify(budget_status(ym, exclude_transfers=exclude))


@app.route("/api/goals", methods=["GET", "POST", "PATCH"])
def api_goals():
    if request.method == "GET":
        return jsonify(list_savings_goals())
    if not db_available():
        return jsonify({"ok": False, "error": "Database required"}), 400
    data = request.get_json(silent=True) or {}
    if request.method == "POST":
        try:
            gid = create_savings_goal(
                name=str(data.get("name", "Goal")).strip(),
                target_amount=float(data.get("target_amount", 0)),
                target_date=str(data.get("target_date") or "").strip() or None,
                linked_category=str(data.get("linked_category") or "").strip() or None,
            )
        except (TypeError, ValueError) as e:
            return jsonify({"ok": False, "error": str(e)}), 400
        return jsonify({"ok": True, "id": gid})
    gid = str(data.get("id", "")).strip()
    if not gid:
        return jsonify({"ok": False, "error": "id required"}), 400
    try:
        update_goal_saved(gid, float(data.get("saved_amount", 0)))
    except (TypeError, ValueError) as e:
        return jsonify({"ok": False, "error": str(e)}), 400
    return jsonify({"ok": True})


@app.route("/api/loans", methods=["GET", "POST"])
def api_loans():
    if request.method == "GET":
        return jsonify({"entries": list_loans(), "balances": loan_balances()})
    if not db_available():
        return jsonify({"ok": False, "error": "Database required"}), 400
    data = request.get_json(silent=True) or {}
    try:
        lid = add_loan_entry(
            counterparty=str(data.get("counterparty", "")).strip(),
            direction=str(data.get("direction", "lent")).strip(),
            amount=float(data.get("amount", 0)),
            note=str(data.get("note") or "").strip() or None,
            txn_date=str(data.get("date") or "").strip() or None,
        )
    except (TypeError, ValueError) as e:
        return jsonify({"ok": False, "error": str(e)}), 400
    return jsonify({"ok": True, "id": lid})


@app.route("/api/scenarios", methods=["GET", "POST"])
def api_scenarios():
    if request.method == "GET":
        return jsonify(list_scenarios())
    if not db_available():
        return jsonify({"ok": False, "error": "Database required"}), 400
    data = request.get_json(silent=True) or {}
    try:
        sid = create_scenario(
            name=str(data.get("name", "Scenario")).strip(),
            monthly_income_delta=float(data.get("monthly_income_delta", 0)),
            monthly_expense_delta=float(data.get("monthly_expense_delta", 0)),
            one_time_cash=float(data.get("one_time_cash", 0)),
        )
    except (TypeError, ValueError) as e:
        return jsonify({"ok": False, "error": str(e)}), 400
    return jsonify({"ok": True, "id": sid})


@app.route("/api/status")
def api_status():
    return jsonify({"db": db_available()})


@app.route("/api/clear", methods=["POST"])
def api_clear():
    include_mappings = bool((request.get_json(silent=True) or {}).get("include_mappings"))
    result = clear_entries(include_mappings=include_mappings)
    return jsonify({"ok": True, **result})


@app.route("/api/export.csv")
def api_export_csv():
    fa = _filter_args()
    fa.pop("limit", None)
    csv_text = export_transactions_csv(
        date_from=fa["date_from"],
        date_to=fa["date_to"],
        category=fa["category"],
        source_bank=fa["source_bank"],
        account_id=fa["account_id"],
        merchant_q=fa["merchant_q"],
        amount_min=fa["amount_min"],
        amount_max=fa["amount_max"],
        exclude_transfers=fa["exclude_transfers"],
        limit=10000,
    )
    return Response(
        csv_text,
        mimetype="text/csv",
        headers={"Content-Disposition": "attachment; filename=finance_tracer_export.csv"},
    )


@app.route("/api/upload-csv", methods=["POST"])
def api_upload_csv():
    uploaded = request.files.get("file")
    if uploaded is None or not uploaded.filename:
        return jsonify({"ok": False, "error": "No file uploaded"}), 400
    if not uploaded.filename.lower().endswith(".csv"):
        return jsonify({"ok": False, "error": "Only .csv files are supported"}), 400

    paths = get_paths()
    safe_name = secure_filename(uploaded.filename)
    stored_name = f"upload_{int(time.time())}_{safe_name}"
    stored_path = paths.incoming / stored_name
    uploaded.save(stored_path)

    dry_run = not db_available()
    config = load_bank_config(paths)
    mappings = load_merchant_mappings_from_csv(paths) if dry_run else load_merchant_mappings(paths)

    mode = request.form.get("mode", "statement").strip().lower()
    if mode == "canonical" and not dry_run:
        try:
            n = import_canonical_csv_file(stored_path, mappings)
        except Exception as e:
            return jsonify({"ok": False, "error": str(e)}), 400
        try:
            stored_path.unlink(missing_ok=True)
        except OSError:
            pass
        return jsonify({"ok": True, "file": safe_name, "rows": n, "mode": "canonical"})

    processed = process_file(
        stored_path,
        config,
        mappings,
        paths,
        archive_after_process=not dry_run,
        dry_run=dry_run,
    )
    return jsonify({"ok": True, "file": safe_name, "rows": processed, "mode": "local" if dry_run else "db"})


def main():
    bind_host, port = pick_ui_listen_port()
    urls = get_ui_urls(bind_host, port)
    print("Finance Tracer — expenses UI")
    print(f"  Open:  {urls[0]}")
    if len(urls) > 1:
        print(f"  Alt:   {urls[1]}")
    print("  FINANCE_TRACER_PORT / FINANCE_TRACER_BIND — see README")
    print("  Ctrl+C to stop\n")
    app.run(host=bind_host, port=port, debug=False, use_reloader=False)


if __name__ == "__main__":
    main()
