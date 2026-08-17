import pandas as pd

from validation import derive_contract_years_from_ledger


def test_derives_exclusive_end_and_infers_final_end_from_recurring_prepayment_cadence():
    ledger = pd.DataFrame([
        {"subscription_id": "OTHER", "transaction_date": "2024-01-01", "transaction_type": "PREPAYMENT", "amount": 999, "fundid": "other"},
        {"subscription_id": " A-S00001591 ", "transaction_date": "2024-04-01", "transaction_type": "PREPAYMENT", "amount": 1152480, "fundid": "f1"},
        {"subscription_id": "A-S00001591", "transaction_date": "2025-04-01", "transaction_type": "PREPAYMENT", "amount": 1152480, "fundid": "f2"},
        {"subscription_id": "A-S00001591", "transaction_date": "2026-04-01", "transaction_type": "PREPAYMENT", "amount": 1152480, "fundid": "f3"},
    ])
    years = derive_contract_years_from_ledger(ledger, "A-S00001591")
    assert [(y["start"], y["end"]) for y in years] == [
        ("2024-04-01", "2025-04-01"),
        ("2025-04-01", "2026-04-01"),
        ("2026-04-01", "2027-04-01"),
    ]
    assert "12 months" in years[-1]["end_source"]


def test_excludes_fully_voided_prepaid_fund():
    ledger = pd.DataFrame([
        {"subscription_id": "SUB-1", "transaction_date": "2024-01-01", "transaction_type": "PREPAYMENT", "amount": 100, "fundid": "voided"},
        {"subscription_id": "SUB-1", "transaction_date": "2024-01-01", "transaction_type": "PREPAYMENT_CREDIT_BACK", "amount": -100, "fundid": "voided"},
        {"subscription_id": "SUB-1", "transaction_date": "2025-01-01", "transaction_type": "PREPAYMENT", "amount": 200, "fundid": "live"},
    ])
    years = derive_contract_years_from_ledger(ledger, "SUB-1")
    assert len(years) == 1
    assert years[0]["start"] == "2025-01-01"
    assert years[0]["end"] is None
