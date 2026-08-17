import pandas as pd

from reconciliation_engine import reconcile


def years(n=3, commitment=100):
    starts = pd.date_range("2024-01-01", periods=n, freq="YS")
    rows = []
    for i, start in enumerate(starts, 1):
        rows.append({"index": i, "start": start.date().isoformat(), "end": (starts[i].date().isoformat() if i < n else None), "commitment": commitment})
    return rows


def usage(rows):
    return pd.DataFrame(rows, columns=["subscription_id", "usage_date", "quantity"])


def ledger(rows):
    return pd.DataFrame(rows, columns=["subscription_id", "transaction_date", "transaction_type", "amount"])


def run(u, l=None, y=None, addon=None):
    return reconcile(usage(u), ledger(l or []), y or years(), addon or {}, "SUB-1")


def test_fully_passing_subscription():
    result = run([("SUB-1", "2024-01-15", 40), ("SUB-1", "2024-02-15", 20)], [("SUB-1", "2024-01-31", "DRAWDOWN", 40), ("SUB-1", "2024-02-29", "DRAWDOWN", 20)])
    assert result["statuses"]["overall"] == "PASS"
    assert result["totals"]["invariant_passes"]


def test_pure_pull_forward_month():
    result = run([("SUB-1", "2024-01-15", 150)], [("SUB-1", "2024-01-31", "DRAWDOWN", 100), ("SUB-1", "2024-01-31", "PREPAYMENT_ADJUSTMENT", 50)])
    row = [r for r in result["monthly_detail"] if r["event_type"] == "USAGE"][0]
    assert row["drawdown_portion"] == 100
    assert row["pull_forward_portion"] == 50
    assert row["burst_portion"] == 0
    assert result["batch_pull_forward_check"]["status"] == "PASS"


def test_pull_forward_splits_across_multiple_future_years_lifo():
    result = run([("SUB-1", "2024-01-15", 260)], [("SUB-1", "2024-01-31", "DRAWDOWN", 100), ("SUB-1", "2024-01-31", "PREPAYMENT_ADJUSTMENT", 160)])
    row = [r for r in result["monthly_detail"] if r["event_type"] == "USAGE"][0]
    assert row["pull_forward_by_source_year"] == {"3": 100.0, "2": 60.0}
    assert result["pull_forward_event_check"]["expected_by_source_year"] == {"2": 60.0, "3": 100.0}


def test_missing_pull_forward_is_anchored_at_trigger():
    result = run([("SUB-1", "2024-01-15", 150), ("SUB-1", "2025-01-15", 100)], [("SUB-1", "2024-01-31", "DRAWDOWN", 100)])
    assert result["batch_pull_forward_check"]["status"] == "FAIL"
    assert result["batch_pull_forward_check"]["first_trigger_month"] == "2024-01"
    assert result["exception_timeline"]["first_causal_exception"].startswith("begins at 2024-01")
    assert result["pull_forward_event_check"]["missing_by_source_year"] == {"3": 50.0}


def test_pure_burst_has_no_direct_posting_requirement():
    result = run([("SUB-1", "2024-01-15", 300), ("SUB-1", "2024-02-15", 50)], [("SUB-1", "2024-01-31", "DRAWDOWN", 100), ("SUB-1", "2024-01-31", "PREPAYMENT_ADJUSTMENT", 200)])
    row = [r for r in result["monthly_detail"] if r["event_type"] == "USAGE" and r["usage_month"] == "2024-02"][0]
    assert row["burst_portion"] == 50
    assert result["month_checks"][1]["status"] == "PASS / NO_DIRECT_POSTING_EXPECTED"


def test_addon_drawdown_is_applied_before_usage():
    result = run([("SUB-1", "2024-01-15", 80)], [("SUB-1", "2024-01-31", "DRAWDOWN", 100)], addon={1: 20})
    addon_row = [r for r in result["monthly_detail"] if r["event_type"] == "ADDON_DRAWDOWN"][0]
    usage_row = [r for r in result["monthly_detail"] if r["event_type"] == "USAGE"][0]
    assert addon_row["drawdown_portion"] == 20
    assert usage_row["drawdown_portion"] == 80
    assert result["month_checks"][0]["expected_drawdown_posting"] == 100
    # AddOn is already included in allocated DRAWDOWN; it must not be added
    # a second time on the invariant's left side.
    assert result["totals"]["invariant_passes"]
    assert result["statuses"]["model_classification"] == "PASS"


def test_addon_becomes_burst_when_all_future_buckets_already_consumed():
    y = years()
    result = run([("SUB-1", "2024-01-15", 300)], [], y, addon={2: 10})
    addon_row = [r for r in result["monthly_detail"] if r["event_type"] == "ADDON_DRAWDOWN"][0]
    assert addon_row["contract_year"] == 2
    assert addon_row["burst_portion"] == 10


def test_repeated_ledger_posting_is_flagged():
    result = run([("SUB-1", "2024-01-15", 40)], [("SUB-1", "2024-01-31", "DRAWDOWN", 40), ("SUB-1", "2024-01-31", "DRAWDOWN", 40)])
    assert result["repeated_postings"]
    assert result["statuses"]["overall"] == "FAIL"


def test_repeated_signature_is_informational_when_net_ledger_matches():
    result = run(
        [("SUB-1", "2024-01-15", 40)],
        [
            ("SUB-1", "2024-01-31", "DRAWDOWN", -40),
            ("SUB-1", "2024-01-31", "DRAWDOWN", -40),
            ("SUB-1", "2024-01-31", "DRAWDOWN_ADJUSTMENT", 40),
        ],
    )
    assert result["repeated_postings"]
    assert result["statuses"]["direct_monthly_ledger_match"] == "PASS"
    assert result["statuses"]["overall"] == "PASS"


def test_value_mismatch_is_flagged():
    result = run([("SUB-1", "2024-01-15", 40)], [("SUB-1", "2024-01-31", "DRAWDOWN", 30)])
    assert result["statuses"]["direct_monthly_ledger_match"] == "FAIL"
    assert any("Value Mismatch" in e["issue_type"] for e in result["exceptions"])


def test_early_burst_structural_guard_is_present():
    result = run([("SUB-1", "2024-01-15", 350)], [])
    assert all("Early Burst" not in row["issue_type"] for row in result["monthly_detail"])


def test_invariant_failure_is_prominent_when_outside_boundaries():
    result = run([("SUB-1", "2023-12-15", 40)], [])
    assert result["statuses"]["model_classification"] == "FAIL"
    assert not result["totals"]["invariant_passes"]
    assert any(e["issue_type"] == "Usage Outside Contract-Year Boundaries" for e in result["exceptions"])


def test_drawdown_adjustment_and_prepayment_adjustment_variants_are_counted():
    result = run([("SUB-1", "2024-01-15", 150)], [("SUB-1", "2024-01-31", "DRAWDOWN ADJUSTMENT", 100), ("SUB-1", "2024-01-31", "PREPAYMENT ADJUSTMENT", 50)])
    assert result["month_checks"][0]["status"] == "PASS"
    assert result["batch_pull_forward_check"]["status"] == "PASS"


def test_engine_filters_to_exact_selected_subscription():
    usage_frame = usage([("SUB-1", "2024-01-15", 40), ("SUB-2", "2024-01-15", 20)])
    ledger_frame = ledger([("SUB-2", "2024-01-31", "DRAWDOWN ADJUSTMENT", 20)])
    result = reconcile(usage_frame, ledger_frame, [{"index": 1, "start": "2024-01-01", "end": None, "commitment": 100}], {}, " SUB-2 ")
    assert result["metrics"]["total_usage"] == 20.0
    assert result["subscription_id"] == " SUB-2 "
