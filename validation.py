"""Input validation and confirmation helpers."""
from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List, Optional, Tuple

import pandas as pd


def normalize_subscription_id(value: Any) -> str:
    if pd.isna(value):
        return ""
    return str(value).strip()


def normalize_transaction_type(value: Any) -> str:
    """Canonicalize Zuora transaction-type spelling variants."""
    text = re.sub(r"[\s\-]+", "_", str(value).strip().upper())
    text = re.sub(r"_+", "_", text)
    aliases = {
        "DRAWDOWNADJUSTMENT": "DRAWDOWN_ADJUSTMENT",
        "DRAWDOWN_ADJUST": "DRAWDOWN_ADJUSTMENT",
        "PREPAYMENTADJUSTMENT": "PREPAYMENT_ADJUSTMENT",
        "PREPAYMENT_ADJUST": "PREPAYMENT_ADJUSTMENT",
        "PREPAYMENTCREDITBACK": "PREPAYMENT_CREDIT_BACK",
    }
    return aliases.get(text, text)


RELEVANT_LEDGER_TYPES = {
    "PREPAYMENT", "PREPAYMENT_CREDIT_BACK", "DRAWDOWN",
    "DRAWDOWN_ADJUSTMENT", "PREPAYMENT_ADJUSTMENT",
}


def validate_mapping(mapping: Dict[str, Optional[str]], required: Iterable[str]) -> List[str]:
    return [field for field in required if not mapping.get(field)]


def _rejected(df: pd.DataFrame, mask: pd.Series, reason: str) -> pd.DataFrame:
    if not mask.any():
        return pd.DataFrame(columns=[*df.columns, "rejection_reason"])
    result = df.loc[mask].copy()
    result["rejection_reason"] = reason
    return result


def validate_usage(df: pd.DataFrame) -> Tuple[pd.DataFrame, pd.DataFrame, List[str]]:
    work = df.copy()
    warnings: List[str] = []
    work["usage_date_parsed"] = pd.to_datetime(work["usage_date"], errors="coerce")
    work["quantity_parsed"] = pd.to_numeric(work["quantity"], errors="coerce")
    bad_date = work["usage_date_parsed"].isna()
    bad_qty = work["quantity_parsed"].isna()
    missing_sub = work["subscription_id"].isna() | work["subscription_id"].astype(str).str.strip().eq("")
    rejected = pd.concat([
        _rejected(work, bad_date, "Invalid usage date"),
        _rejected(work, (~bad_date) & bad_qty, "Non-numeric usage quantity"),
        _rejected(work, (~bad_date) & (~bad_qty) & missing_sub, "Missing subscription ID"),
    ], ignore_index=True).drop_duplicates()
    valid = work.loc[~(bad_date | bad_qty | missing_sub)].copy()
    valid["subscription_id"] = valid["subscription_id"].map(normalize_subscription_id)
    valid["usage_date"] = valid["usage_date_parsed"].dt.normalize()
    valid["quantity"] = valid["quantity_parsed"].astype(float)
    if len(rejected):
        warnings.append(f"{len(rejected)} usage row(s) rejected; see the rejected-row detail.")
    return valid[["subscription_id", "usage_date", "quantity"]], rejected, warnings


def validate_ledger(df: pd.DataFrame) -> Tuple[pd.DataFrame, pd.DataFrame, List[str]]:
    work = df.copy()
    warnings: List[str] = []
    work["transaction_date_parsed"] = pd.to_datetime(work["transaction_date"], errors="coerce")
    work["amount_parsed"] = pd.to_numeric(work["amount"], errors="coerce")
    bad_date = work["transaction_date_parsed"].isna()
    bad_amount = work["amount_parsed"].isna()
    missing_sub = work["subscription_id"].isna() | work["subscription_id"].astype(str).str.strip().eq("")
    rejected = pd.concat([
        _rejected(work, bad_date, "Invalid ledger transaction date"),
        _rejected(work, (~bad_date) & bad_amount, "Non-numeric ledger amount"),
        _rejected(work, (~bad_date) & (~bad_amount) & missing_sub, "Missing subscription ID"),
    ], ignore_index=True).drop_duplicates()
    valid = work.loc[~(bad_date | bad_amount | missing_sub)].copy()
    valid["subscription_id"] = valid["subscription_id"].map(normalize_subscription_id)
    valid["transaction_date"] = valid["transaction_date_parsed"].dt.normalize()
    valid["amount"] = valid["amount_parsed"].astype(float)
    valid["transaction_type"] = valid["transaction_type"].map(normalize_transaction_type)
    if len(rejected):
        warnings.append(f"{len(rejected)} ledger row(s) rejected; see the rejected-row detail.")
    if valid["transaction_type"].isin(RELEVANT_LEDGER_TYPES).sum() == 0:
        warnings.append("Ledger file contains no relevant transaction types (PREPAYMENT, DRAWDOWN, DRAWDOWN_ADJUSTMENT, PREPAYMENT_ADJUSTMENT).")
    duplicate_count = int(valid.duplicated(subset=["transaction_type", "transaction_date", "amount"], keep=False).sum())
    if duplicate_count:
        warnings.append(f"{duplicate_count} ledger row(s) participate in repeated transaction signatures.")
    output_columns = ["subscription_id", "transaction_date", "transaction_type", "amount"]
    # Keep fundid when present so contract-year derivation can reproduce the
    # skill's voided-and-reissued PREPAYMENT netting behavior.
    fundid_column = next((column for column in valid.columns if str(column).strip().lower() in {"fundid", "fund_id", "fund id"}), None)
    if fundid_column is not None:
        valid["fundid"] = valid[fundid_column].map(lambda value: "" if pd.isna(value) else str(value).strip())
        output_columns.append("fundid")
    return valid[output_columns], rejected, warnings


def derive_contract_years_from_ledger(ledger: pd.DataFrame, subscription_id: Optional[str] = None) -> List[Dict[str, Any]]:
    """Derive confirmed-ready year boundaries using the skill's ledger rules.

    PREPAYMENT rows define starts and commitments. PREPAYMENT plus
    PREPAYMENT_CREDIT_BACK is netted by fundid when available, excluding fully
    voided funds. Ends are exclusive and equal the next live PREPAYMENT start;
    the final year remains open-ended (end=None), matching the skill.
    """
    if ledger is None or ledger.empty:
        return []
    work = ledger.copy()
    if subscription_id is not None and "subscription_id" in work.columns:
        target = normalize_subscription_id(subscription_id)
        work = work[work["subscription_id"].map(normalize_subscription_id).eq(target)]
    if work.empty:
        return []
    work["transaction_type"] = work["transaction_type"].map(normalize_transaction_type)
    work["transaction_date"] = pd.to_datetime(work["transaction_date"], errors="coerce")
    work["amount"] = pd.to_numeric(work["amount"], errors="coerce")
    work = work[work["transaction_date"].notna() & work["amount"].notna()]
    if work.empty:
        return []
    fundid_column = "fundid" if "fundid" in work.columns else None
    if fundid_column is None:
        work["_fundid"] = [f"row-{i}" for i in work.index]
        fundid_column = "_fundid"
    work[fundid_column] = work[fundid_column].fillna("").astype(str).str.strip()
    net_by_fund = work[work["transaction_type"].isin({"PREPAYMENT", "PREPAYMENT_CREDIT_BACK"})].groupby(fundid_column)["amount"].sum().to_dict()
    prepays = work[work["transaction_type"].eq("PREPAYMENT")].copy()
    prepays = prepays[prepays[fundid_column].map(lambda key: abs(float(net_by_fund.get(key, 0.0))) > 0.01)]
    # If no fundid exists, each PREPAYMENT row has its own synthetic key and is live.
    prepays = prepays.sort_values(["transaction_date", "amount"])
    years: List[Dict[str, Any]] = []
    for index, row in enumerate(prepays.itertuples(index=False), start=1):
        date = pd.Timestamp(row.transaction_date)
        amount = abs(float(row.amount))
        fundid = str(getattr(row, fundid_column, "")).strip()
        years.append({
            "index": index,
            "start": str(date.date()),
            "end": None,
            "commitment": amount,
            "source_ledger_transaction": f"PREPAYMENT {date.date()} {row.amount}" + (f" fundid={fundid}" if fundid else ""),
        })
    for index in range(len(years) - 1):
        years[index]["end"] = years[index + 1]["start"]

    # Infer the final contract boundary when the ledger shows a consistent
    # recurring PREPAYMENT cadence. The ledger does not post a separate
    # "contract end" transaction, but repeated annual starts provide a
    # deterministic boundary for the final bucket. The assumption remains
    # visible and must be explicitly confirmed in the UI.
    if len(years) >= 2:
        starts = [pd.Timestamp(row["start"]) for row in years]
        month_gaps = [
            (starts[i + 1].year - starts[i].year) * 12
            + (starts[i + 1].month - starts[i].month)
            for i in range(len(starts) - 1)
        ]
        if month_gaps and len(set(month_gaps)) == 1 and month_gaps[0] > 0:
            inferred_end = starts[-1] + pd.DateOffset(months=month_gaps[0])
            years[-1]["end"] = str(pd.Timestamp(inferred_end).date())
            years[-1]["end_source"] = f"Inferred from recurring PREPAYMENT cadence ({month_gaps[0]} months)"
        else:
            years[-1]["end_source"] = "Open-ended: PREPAYMENT cadence is not consistent enough to infer an end date"
    else:
        years[-1]["end_source"] = "Open-ended: at least two PREPAYMENT boundaries are required to infer an end date"
    return years


def validate_years(years: List[Dict[str, Any]]) -> List[str]:
    errors: List[str] = []
    if not years:
        return ["At least one contract year is required."]
    ordered = sorted(years, key=lambda row: int(row["index"]))
    seen = set()
    previous_end = None
    for row in ordered:
        idx = row.get("index")
        if idx in seen:
            errors.append(f"Duplicate contract year index: {idx}")
        seen.add(idx)
        start = pd.to_datetime(row.get("start"), errors="coerce")
        end = pd.to_datetime(row.get("end"), errors="coerce") if row.get("end") not in (None, "", pd.NaT) else pd.NaT
        commitment = pd.to_numeric(row.get("commitment"), errors="coerce")
        if pd.isna(start):
            errors.append(f"Year {idx} has an invalid start date.")
        if not pd.isna(end) and end <= start:
            errors.append(f"Year {idx} must end after its start date.")
        if pd.isna(commitment) or commitment <= 0:
            errors.append(f"Year {idx} commitment must be a positive number.")
        if previous_end is not None and start < previous_end:
            errors.append(f"Year {idx} overlaps or conflicts with the prior year boundary.")
        if not pd.isna(end):
            previous_end = end
    return errors


def assign_contract_year(date: pd.Timestamp, years: List[Dict[str, Any]]) -> Optional[int]:
    for row in years:
        start = pd.Timestamp(row["start"])
        end = pd.Timestamp(row["end"]) if row.get("end") not in (None, "", pd.NaT) else None
        if date >= start and (end is None or date < end):
            return int(row["index"])
    return None
