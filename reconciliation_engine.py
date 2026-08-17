"""Deterministic prepaid balance reconciliation engine.

No AI or probabilistic logic is used here: all allocations, ledger comparisons,
status flags, and totals are calculated from normalized inputs and confirmed
assumptions.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional, Tuple

import pandas as pd

from validation import assign_contract_year, normalize_subscription_id, normalize_transaction_type, validate_years

TOLERANCE = 0.005


def _money(value: float) -> float:
    return round(float(value), 6)


def _month(value: pd.Timestamp) -> str:
    return pd.Timestamp(value).strftime("%Y-%m")


def _activity(drawdown: float, pull_forward: float, burst: float, addon: bool = False) -> str:
    if addon:
        return "ADDON_DRAWDOWN"
    # Match the skill's reader-facing classification precedence: any burst
    # makes the usage event BURST; otherwise any pull-forward makes it
    # PULL-FORWARD. The detailed portions remain available separately.
    if burst > TOLERANCE:
        return "BURST"
    if pull_forward > TOLERANCE:
        return "PULL-FORWARD"
    if drawdown > TOLERANCE:
        return "DRAWDOWN"
    return "NO_USAGE"


def _allocate(amount: float, current_year: int, balances: Dict[int, float], ordered_years: List[int]) -> Dict[str, Any]:
    remaining = max(0.0, float(amount))
    drawdown = min(remaining, max(0.0, balances[current_year]))
    balances[current_year] = _money(balances[current_year] - drawdown)
    remaining -= drawdown
    by_source: Dict[str, float] = {}
    if remaining > TOLERANCE:
        for source_year in reversed([y for y in ordered_years if y > current_year]):
            available = max(0.0, balances[source_year])
            taken = min(remaining, available)
            if taken > TOLERANCE:
                balances[source_year] = _money(balances[source_year] - taken)
                by_source[str(source_year)] = _money(taken)
                remaining -= taken
            if remaining <= TOLERANCE:
                break
    burst = max(0.0, remaining)
    return {"drawdown": _money(drawdown), "pull_forward": _money(sum(by_source.values())), "burst": _money(burst), "by_source": by_source}


def _apply_rollover(year_index: int, balances: Dict[int, float], rollover_done: set, years_by_index: Dict[int, Dict[str, Any]]) -> float:
    if year_index in rollover_done:
        return 0.0
    previous = year_index - 1
    if previous not in balances:
        rollover_done.add(year_index)
        return 0.0
    carry = max(0.0, balances[previous])
    if carry > TOLERANCE:
        balances[year_index] = _money(balances[year_index] + carry)
        balances[previous] = 0.0
    rollover_done.add(year_index)
    years_by_index[year_index]["rollover_in"] = _money(carry)
    return _money(carry)


def _derive_issue_type(row: Dict[str, Any], expected: float, posted: float, missing_pf: bool, repeated: bool, addon: bool = False) -> str:
    issues = []
    if repeated:
        issues.append("Repeated Posting / Double Dip")
    if abs(expected - posted) > TOLERANCE:
        issues.append("Direct Monthly Posting Mismatch")
        if posted > TOLERANCE:
            issues.append("Value Mismatch")
    if missing_pf:
        issues.append("Downstream Symptom of Missing Pull-Forward")
    if row.get("burst", 0.0) > TOLERANCE and row.get("future_balance_after", 0.0) > TOLERANCE:
        issues.append("Early Burst")
    return "; ".join(dict.fromkeys(issues))


def reconcile(
    usage: pd.DataFrame,
    ledger: Optional[pd.DataFrame],
    contract_years: List[Dict[str, Any]],
    addon_by_year: Optional[Dict[int, float]] = None,
    subscription_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Reconcile one subscription using confirmed years and AddOn assumptions."""
    errors = validate_years(contract_years)
    if errors:
        raise ValueError("Invalid contract-year assumptions: " + " | ".join(errors))
    addon_by_year = {int(k): float(v or 0) for k, v in (addon_by_year or {}).items()}
    years = sorted([{**row, "index": int(row["index"]), "start": str(pd.Timestamp(row["start"]).date()), "end": (str(pd.Timestamp(row["end"]).date()) if row.get("end") not in (None, "", pd.NaT) else None), "commitment": float(row["commitment"]), "addon": addon_by_year.get(int(row["index"]), 0.0), "rollover_in": 0.0} for row in contract_years], key=lambda row: row["index"])
    years_by_index = {row["index"]: row for row in years}
    ordered_years = [row["index"] for row in years]
    balances = {row["index"]: float(row["commitment"]) for row in years}
    rollover_done: set = set()

    work = usage.copy()
    work["usage_date"] = pd.to_datetime(work["usage_date"])
    work["quantity"] = pd.to_numeric(work["quantity"]).astype(float)
    if subscription_id is not None:
        work = work[work["subscription_id"].map(normalize_subscription_id) == normalize_subscription_id(subscription_id)]
    work = work.sort_values("usage_date").reset_index(drop=True)

    ledger_work = ledger.copy() if ledger is not None else pd.DataFrame(columns=["subscription_id", "transaction_date", "transaction_type", "amount"])
    if not ledger_work.empty:
        ledger_work["transaction_date"] = pd.to_datetime(ledger_work["transaction_date"])
        ledger_work["amount"] = pd.to_numeric(ledger_work["amount"]).astype(float)
        ledger_work["transaction_type"] = ledger_work["transaction_type"].map(normalize_transaction_type)
        if subscription_id is not None and "subscription_id" in ledger_work:
            ledger_work = ledger_work[ledger_work["subscription_id"].map(normalize_subscription_id) == normalize_subscription_id(subscription_id)]

    duplicate_signatures = Counter((str(row.transaction_type), _month(row.transaction_date), round(float(row.amount), 6)) for row in ledger_work.itertuples())
    repeated_months = defaultdict(list)
    for (transaction_type, month, amount), count in duplicate_signatures.items():
        if count > 1:
            repeated_months[month].append({"transaction_type": transaction_type, "date": month, "amount": amount, "count": count})

    month_rows: List[Dict[str, Any]] = []
    timeline_usage = []
    usage_outside: List[Dict[str, Any]] = []

    # Every AddOn is a separate deterministic activity line. It is timestamped at year start.
    events: List[Tuple[pd.Timestamp, int, str, float, Optional[int]]] = []
    for row in work.itertuples(index=False):
        year_index = assign_contract_year(pd.Timestamp(row.usage_date), years)
        if year_index is None:
            usage_outside.append({"usage_date": _month(pd.Timestamp(row.usage_date)), "quantity": float(row.quantity), "reason": "Usage row outside all contract-year boundaries"})
        else:
            events.append((pd.Timestamp(row.usage_date), 1, "USAGE", float(row.quantity), year_index))
    for year in years:
        if year["addon"] > TOLERANCE:
            events.append((pd.Timestamp(year["start"]), 0, "ADDON_DRAWDOWN", float(year["addon"]), year["index"]))
    events.sort(key=lambda event: (event[0], event[1]))

    for event_date, _, event_type, amount, year_index in events:
        assert year_index is not None
        _apply_rollover(year_index, balances, rollover_done, years_by_index)
        before = dict(balances)
        alloc = _allocate(amount, year_index, balances, ordered_years)
        future_balance_after = sum(max(0.0, balances[y]) for y in ordered_years if y > year_index)
        current_balance_after = max(0.0, balances[year_index])
        row = {
            "usage_month": _month(event_date),
            "usage_date": str(event_date.date()),
            "contract_year": year_index,
            "total_quantity": _money(amount),
            "activity": _activity(alloc["drawdown"], alloc["pull_forward"], alloc["burst"], event_type == "ADDON_DRAWDOWN"),
            "drawdown_portion": alloc["drawdown"],
            "pull_forward_portion": alloc["pull_forward"],
            "pull_forward_source_year": ", ".join(f"Y{k}: {v:.2f}" for k, v in alloc["by_source"].items()),
            "pull_forward_by_source_year": alloc["by_source"],
            "burst_portion": alloc["burst"],
            "addon_amount": _money(amount if event_type == "ADDON_DRAWDOWN" else 0.0),
            "event_type": event_type,
            "own_bucket_balance_after": _money(current_balance_after),
            "future_balance_after": _money(future_balance_after),
            "bucket_balances_after": {str(k): _money(v) for k, v in balances.items()},
            "bucket_balances_before": {str(k): _money(v) for k, v in before.items()},
        }
        month_rows.append(row)

    # Aggregate usage and AddOn by month for monthly DRAWDOWN check.
    usage_rows = [row for row in month_rows if row["event_type"] == "USAGE"]
    addon_rows = [row for row in month_rows if row["event_type"] == "ADDON_DRAWDOWN"]
    month_groups: Dict[str, Dict[str, Any]] = {}
    for row in usage_rows + addon_rows:
        group = month_groups.setdefault(row["usage_month"], {"usage": [], "addon": [], "drawdown": 0.0, "pull_forward": 0.0, "burst": 0.0, "addon_amount": 0.0, "source": defaultdict(float)})
        group["usage" if row["event_type"] == "USAGE" else "addon"].append(row)
        group["drawdown"] += row["drawdown_portion"]
        group["pull_forward"] += row["pull_forward_portion"]
        group["burst"] += row["burst_portion"]
        group["addon_amount"] += row["addon_amount"]
        for key, value in row["pull_forward_by_source_year"].items():
            group["source"][key] += value

    ledger_monthly: Dict[str, Dict[str, float]] = defaultdict(lambda: defaultdict(float))
    for row in ledger_work.itertuples(index=False):
        ledger_monthly[_month(row.transaction_date)][str(row.transaction_type)] += float(row.amount)
    direct_checks: List[Dict[str, Any]] = []
    for month, group in sorted(month_groups.items()):
        expected = _money(group["drawdown"] + group["addon_amount"] * 0.0)  # AddOn drawdown is already allocated in drawdown.
        posted_net = _money(sum(ledger_monthly[month].get(transaction_type, 0.0) for transaction_type in ("DRAWDOWN", "DRAWDOWN_ADJUSTMENT")))
        posted_magnitude = _money(abs(posted_net))
        variance = _money(abs(expected - posted_magnitude))
        status = "PASS" if variance <= TOLERANCE else "FAIL"
        if expected <= TOLERANCE and posted_magnitude <= TOLERANCE:
            status = "PASS / NO_DIRECT_POSTING_EXPECTED"
        direct_checks.append({"usage_month": month, "expected_drawdown_posting": expected, "zuora_net_posted": posted_net, "actual_posted_drawdown_magnitude": posted_magnitude, "absolute_variance": variance, "status": status, "repeated_posting": bool(repeated_months.get(month))})

    # Batch pull-forward: expected is the sum from every deterministic source year.
    expected_by_source_year: Dict[str, float] = defaultdict(float)
    for row in month_rows:
        for key, value in row["pull_forward_by_source_year"].items():
            expected_by_source_year[key] += value
    expected_by_source_year = {key: _money(value) for key, value in sorted(expected_by_source_year.items(), key=lambda item: int(item[0]))}
    actual_adjustment = _money(sum(float(value) for value in ledger_monthly_month_type(ledger_work, "PREPAYMENT_ADJUSTMENT")))
    # Compare magnitude because extracts can represent credits as negative signed amounts.
    actual_adjustment_magnitude = _money(abs(actual_adjustment))
    expected_pf = _money(sum(expected_by_source_year.values()))
    pf_variance = _money(abs(expected_pf - actual_adjustment_magnitude))
    first_trigger = next((row["usage_month"] for row in month_rows if row["pull_forward_portion"] > TOLERANCE), None)
    missing_by_source = {key: _money(max(0.0, value - (actual_adjustment_magnitude * value / expected_pf if expected_pf else 0.0))) for key, value in expected_by_source_year.items()}
    if actual_adjustment_magnitude <= TOLERANCE and expected_pf > TOLERANCE:
        missing_by_source = dict(expected_by_source_year)
    batch_status = "PASS" if pf_variance <= TOLERANCE else "FAIL"
    batch_check = {"status": batch_status, "expected": expected_pf, "actual": actual_adjustment_magnitude, "variance": pf_variance, "first_trigger_month": first_trigger}

    first_missing_trigger = first_trigger if batch_status == "FAIL" else None
    first_downstream = None
    if first_missing_trigger:
        later_failed = [check["usage_month"] for check in direct_checks if check["usage_month"] > first_missing_trigger and check["status"] == "FAIL"]
        first_downstream = later_failed[0] if later_failed else None

    # Apply statuses and issue explanations to month-level usage rows.
    direct_by_month = {check["usage_month"]: check for check in direct_checks}
    for row in month_rows:
        month_check = direct_by_month[row["usage_month"]]
        downstream = bool(first_missing_trigger and row["usage_month"] > first_missing_trigger and month_check["status"] == "FAIL")
        row["expected_drawdown_posting"] = month_check["expected_drawdown_posting"]
        row["zuora_net_posted"] = month_check["zuora_net_posted"]
        row["actual_posted_drawdown_magnitude"] = month_check["actual_posted_drawdown_magnitude"]
        row["absolute_variance"] = month_check["absolute_variance"]
        row["ledger_status"] = month_check["status"]
        row["classification_status"] = "FAIL" if "Early Burst" in _derive_issue_type(row, row["expected_drawdown_posting"], row["actual_posted_drawdown_magnitude"], False, False) else "PASS"
        issue = _derive_issue_type(row, row["expected_drawdown_posting"], row["actual_posted_drawdown_magnitude"], downstream, bool(repeated_months.get(row["usage_month"])))
        if downstream and "Downstream Symptom of Missing Pull-Forward" not in issue:
            issue = "Downstream Symptom of Missing Pull-Forward" + ("; " + issue if issue else "")
        row["issue_type"] = issue or ""
        row["explanation"] = _explain_row(row, downstream, first_missing_trigger)

    total_usage = _money(sum(row["total_quantity"] for row in usage_rows))
    total_addon = _money(sum(row["total_quantity"] for row in addon_rows))
    total_drawdown = _money(sum(row["drawdown_portion"] for row in month_rows))
    total_pull_forward = _money(sum(row["pull_forward_portion"] for row in month_rows))
    total_burst = _money(sum(row["burst_portion"] for row in month_rows))
    # AddOn is a separate auditable event line, but its allocated portions are
    # already included in total_drawdown / total_pull_forward / total_burst.
    # Therefore the allocated-outflow side must not add total_addon again.
    # The skill invariant is: allocated activity = regular usage + AddOn input.
    invariant_left = _money(total_drawdown + total_pull_forward + total_burst)
    expected_total = _money(total_usage + total_addon)
    invariant_passes = abs(invariant_left - expected_total) <= TOLERANCE and not usage_outside

    model_status = "PASS" if invariant_passes and not usage_outside else "FAIL"
    direct_mismatches = [check for check in direct_checks if check["status"] == "FAIL"]
    direct_status = "PASS" if not direct_mismatches else "FAIL"
    root_exceptions = []
    if batch_status == "FAIL":
        root_exceptions.append("Missing Pull-Forward")
    if not invariant_passes:
        root_exceptions.append("Grand-Total Invariant Failure")
    independent_direct = [check for check in direct_mismatches if not (first_missing_trigger and check["usage_month"] > first_missing_trigger)]
    if independent_direct:
        root_exceptions.append("Direct Monthly Posting Mismatch")
    if repeated_months:
        root_exceptions.append("Repeated Posting / Double Dip")
    early_burst = [row for row in month_rows if "Early Burst" in row["issue_type"]]
    if early_burst:
        root_exceptions.append("Early Burst")
    # Repeated signatures are reported as an auditable known-issue pattern,
    # but the skill treats them as informational unless they create a net
    # ledger mismatch. They must not independently override the three
    # reconciliation dimensions.
    overall = "PASS" if model_status == "PASS" and direct_status == "PASS" and batch_status == "PASS" and not early_burst else "FAIL"

    timeline = _build_timeline(first_missing_trigger, first_downstream, month_rows, direct_mismatches, batch_status, direct_by_month)
    totals = {
        "total_usage": total_usage,
        "total_addon": total_addon,
        "total_drawdown": total_drawdown,
        "total_pull_forward": total_pull_forward,
        "total_burst": total_burst,
        "total_expected_posting": _money(sum(check["expected_drawdown_posting"] for check in direct_checks)),
        "total_posted_drawdown": _money(sum(check["actual_posted_drawdown_magnitude"] for check in direct_checks)),
        "total_posted_prepayment_adjustment": actual_adjustment_magnitude,
        "total_variance": _money(sum(check["absolute_variance"] for check in direct_checks) + pf_variance),
        "invariant_left_side": invariant_left,
        "invariant_right_side": expected_total,
        "invariant_passes": invariant_passes,
        "final_bucket_balances": {str(k): _money(v) for k, v in balances.items()},
    }
    exceptions = _build_exceptions(month_rows, batch_check, missing_by_source, timeline, repeated_months, usage_outside, invariant_passes)
    result = {
        "calculation_timestamp": datetime.now(timezone.utc).isoformat(),
        "subscription_id": str(subscription_id) if subscription_id is not None else None,
        "period": {"start": min((row["usage_month"] for row in month_rows), default=None), "end": max((row["usage_month"] for row in month_rows), default=None)},
        "contract_years": years,
        "addon_by_year": {str(k): _money(v) for k, v in addon_by_year.items()},
        "statuses": {"model_classification": model_status, "direct_monthly_ledger_match": direct_status, "batch_pull_forward_execution": batch_status, "overall": overall},
        "metrics": {"total_usage": total_usage, "total_calculated_drawdown": total_drawdown, "total_calculated_pull_forward": total_pull_forward, "total_calculated_burst": total_burst, "total_addon": total_addon, "total_posted_drawdown": totals["total_posted_drawdown"], "total_posted_prepayment_adjustment": actual_adjustment_magnitude, "total_variance": totals["total_variance"], "root_cause_exceptions": len(root_exceptions), "direct_monthly_mismatches": len(direct_mismatches), "downstream_symptoms": sum(1 for row in month_rows if "Downstream Symptom" in row["issue_type"])},
        "totals": totals,
        "batch_pull_forward_check": batch_check,
        "pull_forward_event_check": {"first_trigger_month": first_trigger, "expected_by_source_year": expected_by_source_year, "missing_by_source_year": missing_by_source},
        "month_checks": direct_checks,
        "monthly_detail": month_rows,
        "exception_timeline": timeline,
        "exceptions": exceptions,
        "data_quality_warnings": usage_outside,
        "repeated_postings": {month: rows for month, rows in repeated_months.items()},
        "assumptions": {"model": "Cascading LIFO pull-forward across all future buckets; own bucket first; AddOn before usage", "ledger_monthly_match": "Expected DRAWDOWN posting equals calculated own-bucket usage drawdown plus AddOn drawdown allocated through the same model", "batch_pull_forward_match": "Calculated pull-forward compared in aggregate to net signed PREPAYMENT_ADJUSTMENT magnitude; timing may be batched", "invariant": "Drawdown + Pull-Forward + Burst + AddOn = Total Usage + AddOn activity rows"},
    }
    return result


def ledger_monthly_month_type(ledger: pd.DataFrame, transaction_type: str) -> List[float]:
    if ledger is None or ledger.empty:
        return []
    target = normalize_transaction_type(transaction_type)
    return [float(row.amount) for row in ledger.itertuples(index=False) if normalize_transaction_type(row.transaction_type) == target]


def _explain_row(row: Dict[str, Any], downstream: bool, trigger: Optional[str]) -> str:
    pieces = [f"Expected DRAWDOWN {row['expected_drawdown_posting']:.2f}; posted magnitude {row['actual_posted_drawdown_magnitude']:.2f}; absolute variance {row['absolute_variance']:.2f}."]
    if row["activity"] == "BURST":
        pieces.append("Burst is a model classification and does not require a prepaid ledger posting.")
    if downstream:
        pieces.append(f"Downstream symptom of missing pull-forward that begins at {trigger}.")
    elif row["pull_forward_portion"] > TOLERANCE:
        pieces.append("Pull-forward is reconciled separately against the batch PREPAYMENT_ADJUSTMENT total.")
    if row["event_type"] == "ADDON_DRAWDOWN":
        pieces.append("Recurring AddOn was applied before usage for the contract year.")
    return " ".join(pieces)


def _build_timeline(trigger: Optional[str], downstream: Optional[str], rows: List[Dict[str, Any]], direct_mismatches: List[Dict[str, Any]], batch_status: str, direct_by_month: Optional[Dict[str, Dict[str, Any]]] = None) -> Dict[str, Any]:
    if batch_status == "FAIL" and trigger:
        current = max((row["usage_month"] for row in rows if row["usage_month"] >= trigger), default=trigger)
        trigger_check = (direct_by_month or {}).get(trigger, {})
        trigger_direct = "PASS" if trigger_check.get("status", "FAIL").startswith("PASS") else "FAIL"
        return {"first_causal_exception": f"begins at {trigger} — Missing Pull-Forward", "first_direct_ledger_symptom": f"first observed downstream symptom {downstream}" if downstream else "first observed downstream symptom None observed in supplied ledger", "propagation": f"Missing pull-forward begins at {trigger}; later bucket availability and DRAWDOWN postings can diverge downstream.", "current_state": f"Latest affected month is {current}; batch pull-forward execution remains FAIL.", "trigger_direct_month_check": f"Direct month check at trigger: {trigger_direct}", "trigger_pull_forward_execution": "Pull-forward execution at trigger: FAIL or MISSING"}
    if direct_mismatches:
        first = direct_mismatches[0]["usage_month"]
        latest = direct_mismatches[-1]["usage_month"]
        return {"first_causal_exception": f"begins at {first} — Direct Monthly Posting Mismatch", "first_direct_ledger_symptom": f"first observed downstream symptom {first}", "propagation": "Direct DRAWDOWN posting differs from the deterministic expected amount.", "current_state": f"Latest affected month is {latest}; direct monthly ledger match remains FAIL.", "trigger_direct_month_check": "N/A", "trigger_pull_forward_execution": "N/A"}
    return {"first_causal_exception": "None", "first_direct_ledger_symptom": "None", "propagation": "No exception propagation detected.", "current_state": "All supplied months reconcile under the confirmed assumptions.", "trigger_direct_month_check": "N/A", "trigger_pull_forward_execution": "N/A"}


def _build_exceptions(rows, batch_check, missing_by_source, timeline, repeated_postings, usage_outside, invariant_passes):
    exceptions = []
    if batch_check["status"] == "FAIL":
        exceptions.append({"issue_type": "Missing Pull-Forward", "root_cause": True, "affected_month": batch_check["first_trigger_month"], "contract_year": None, "expected": batch_check["expected"], "found": batch_check["actual"], "variance": batch_check["variance"], "explanation": f"Pull-forward exception begins at {batch_check['first_trigger_month']}; missing by source year: {missing_by_source}."})
    for row in rows:
        if row["issue_type"]:
            downstream = "Downstream Symptom" in row["issue_type"]
            exceptions.append({"issue_type": row["issue_type"], "root_cause": not downstream, "affected_month": row["usage_month"], "contract_year": row["contract_year"], "expected": row["expected_drawdown_posting"], "found": row["actual_posted_drawdown_magnitude"], "variance": row["absolute_variance"], "explanation": row["explanation"]})
    for month, duplicates in repeated_postings.items():
        exceptions.append({"issue_type": "Repeated Posting / Double Dip", "root_cause": True, "affected_month": month, "contract_year": None, "expected": None, "found": None, "variance": None, "explanation": f"Repeated transaction signatures found: {duplicates}. Confirm whether duplicates net to zero."})
    for warning in usage_outside:
        exceptions.append({"issue_type": "Usage Outside Contract-Year Boundaries", "root_cause": True, "affected_month": warning["usage_date"], "contract_year": None, "expected": None, "found": warning["quantity"], "variance": None, "explanation": warning["reason"]})
    if not invariant_passes:
        exceptions.append({"issue_type": "Grand-Total Invariant Failure", "root_cause": True, "affected_month": None, "contract_year": None, "expected": None, "found": None, "variance": None, "explanation": "Drawdown + Pull-Forward + Burst + AddOn does not tie to Total Usage under the supplied data."})
    return exceptions
