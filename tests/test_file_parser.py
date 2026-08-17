import pandas as pd

from file_parser import apply_mapping, detect_columns, inspect_workbook
from validation import validate_ledger, validate_usage


def test_alias_detection_and_validation(tmp_path):
    path = tmp_path / "usage.xlsx"
    pd.DataFrame({"SubscriptionNumber": ["SUB-1"], "STARTDATE": ["2024-01-01"], "QTY": [10]}).to_excel(path, index=False)
    info = inspect_workbook(path, "usage")
    df = info.sheets["Sheet1"]
    mapping = detect_columns(df, "usage")
    assert mapping == {"subscription_id": "SubscriptionNumber", "usage_date": "STARTDATE", "quantity": "QTY"}
    valid, rejected, warnings = validate_usage(apply_mapping(df, mapping, "usage"))
    assert len(valid) == 1 and rejected.empty


def test_rejected_rows_are_retained_with_reason():
    frame = pd.DataFrame({"subscription_id": ["SUB-1", None], "usage_date": ["not-a-date", "2024-01-01"], "quantity": ["x", 2]})
    valid, rejected, warnings = validate_usage(frame)
    assert len(valid) == 0
    assert len(rejected) == 2
    assert "rejection_reason" in rejected.columns


def test_ledger_type_warning_for_irrelevant_types():
    frame = pd.DataFrame({"subscription_id": ["SUB-1"], "transaction_date": ["2024-01-01"], "transaction_type": ["OTHER"], "amount": [10]})
    valid, rejected, warnings = validate_ledger(frame)
    assert any("no relevant transaction types" in warning.lower() for warning in warnings)


def test_csv_usage_and_ledger_are_supported(tmp_path):
    usage_path = tmp_path / "usage.csv"
    ledger_path = tmp_path / "ledger.csv"
    pd.DataFrame({"SUBSCRIPTION_ID": [" SUB-1 "], "STARTDATE": ["2024-01-01"], "QTY": [10]}).to_csv(usage_path, index=False)
    pd.DataFrame({"SubscriptionName": ["SUB-1"], "TransactionDate": ["2024-01-31"], "PrepaidBalanceTransactionType": ["DRAWDOWN ADJUSTMENT"], "Amount": [10]}).to_csv(ledger_path, index=False)
    usage_info = inspect_workbook(usage_path, "usage")
    ledger_info = inspect_workbook(ledger_path, "ledger")
    uv, ur, _ = validate_usage(apply_mapping(usage_info.sheets["CSV"], detect_columns(usage_info.sheets["CSV"], "usage"), "usage"))
    lv, lr, _ = validate_ledger(apply_mapping(ledger_info.sheets["CSV"], detect_columns(ledger_info.sheets["CSV"], "ledger"), "ledger"))
    assert uv.iloc[0]["subscription_id"] == "SUB-1"
    assert lv.iloc[0]["transaction_type"] == "DRAWDOWN_ADJUSTMENT"


def test_multi_subscription_rows_are_normalized_without_cross_contamination():
    frame = pd.DataFrame({"subscription_id": [" SUB-1 ", "SUB-2"], "usage_date": ["2024-01-01", "2024-01-01"], "quantity": [10, 20]})
    valid, rejected, warnings = validate_usage(frame)
    assert set(valid["subscription_id"]) == {"SUB-1", "SUB-2"}


def test_usage_qty_precedes_blank_usage_review_amount():
    frame = pd.DataFrame({"SUBSCRIPTION_ID": ["A-S00001591"], "STARTDATE": ["2024-04-01"], "QTY": [99348.36], "USAGEREVIEWAMOUNT": [None]})
    mapping = detect_columns(frame, "usage")
    assert mapping["quantity"] == "QTY"
    valid, rejected, warnings = validate_usage(apply_mapping(frame, mapping, "usage"))
    assert len(valid) == 1 and valid.iloc[0]["quantity"] == 99348.36
