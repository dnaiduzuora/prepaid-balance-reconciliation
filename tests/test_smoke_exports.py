import pandas as pd

from reconciliation_engine import reconcile
from report_generator import excel_bytes, html_report, json_bytes


def test_report_exports_are_nonempty():
    usage = pd.DataFrame([{"subscription_id": "SUB-1", "usage_date": "2024-01-15", "quantity": 40}])
    ledger = pd.DataFrame([{"subscription_id": "SUB-1", "transaction_date": "2024-01-31", "transaction_type": "DRAWDOWN", "amount": 40}])
    years = [{"index": 1, "start": "2024-01-01", "end": None, "commitment": 100}]
    result = reconcile(usage, ledger, years, {}, "SUB-1")
    assert len(excel_bytes(result)) > 1000
    assert "Executive Summary" in html_report(result)
    assert b"\"monthly_detail\"" in json_bytes(result)
