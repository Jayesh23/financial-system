from decimal import Decimal

import pandas as pd
from pandas import Timestamp

from finance_tracer.pipeline import (
    canonicalize,
    categorize_df,
    detect_bank_from_filename,
    drop_excluded_descriptions,
    import_row_id,
)


def test_import_row_id_stable_across_filename_and_decimal_format():
    aid = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
    a = import_row_id(aid, "2026-03-01", Decimal("-100.00"), "UPI-SWIGGY 1")
    b = import_row_id(aid, "2026-03-01", Decimal("-100"), "UPI-SWIGGY 1")
    assert a == b
    c = import_row_id(aid, "2026-03-01", Decimal("-100.00"), "different")
    assert a != c
    d = import_row_id(aid, Timestamp("2026-03-01"), Decimal("-100.00"), "UPI-SWIGGY 1")
    assert d == a


def test_detect_bank_from_filename():
    config = {
        "banks": {
            "SBI": {"file_patterns": ["SBI"]},
            "generic": {"file_patterns": []},
        }
    }
    assert detect_bank_from_filename("March_SBI_Statement.csv", config) == "SBI"
    assert detect_bank_from_filename("other.csv", config) == "generic"


def test_canonicalize_and_categorize():
    df = pd.DataFrame(
        {
            "Value Date": ["01/03/2026", "02/03/2026"],
            "Narration": ["SWIGGY ORDER", "UBER RIDE"],
            "Debit": ["200.00", "300.00"],
            "Credit": ["", ""],
        }
    )
    config = {
        "banks": {
            "SBI": {
                "mappings": {
                    "date": ["Value Date"],
                    "description": ["Narration"],
                    "debit": ["Debit"],
                    "credit": ["Credit"],
                }
            }
        }
    }

    canon = canonicalize(df, config, "SBI")
    assert canon["amount"].tolist() == [Decimal("-200.00"), Decimal("-300.00")]

    categorized = categorize_df(canon, {"SWIGGY": "Food:Delivery", "UBER": "Transport:Taxi"})
    assert categorized["category"].tolist() == ["Food:Delivery", "Transport:Taxi"]


def test_starbucks_and_feather_not_overridden_by_ola_token():
    """Pinned narrations run before fuzzy match so OLA token cannot steal Starbucks / wine shop."""
    df = pd.DataFrame(
        {
            "description": ["TATA STARBUCKS PRIVATE GOA", "FEATHER WEIGHT WINES MUMBAI"],
            "amount": [Decimal("-500"), Decimal("-1200")],
        }
    )
    out = categorize_df(df, {"OLA": "Transport:Taxi", "UBER": "Transport:Taxi"})
    assert out["category"].tolist() == ["Dining", "Groceries"]


def test_drop_excludes_credit_card_payment():
    canon = pd.DataFrame(
        {
            "description": ["UPI-SWIGGY", "NEFT CREDIT CARD PAYMENT HDFC", "ATM CASH"],
            "amount": [Decimal("-100"), Decimal("-5000"), Decimal("-2000")],
        }
    )
    out = drop_excluded_descriptions(canon)
    assert len(out) == 2
    assert "SWIGGY" in out["description"].iloc[0]
    assert "ATM" in out["description"].iloc[1]

