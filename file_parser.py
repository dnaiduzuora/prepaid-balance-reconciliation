"""Delimited/Excel loading, worksheet inspection, alias detection, and normalization."""
from __future__ import annotations

from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from typing import Any, Dict, Optional

import pandas as pd


SUPPORTED_INPUT_EXTENSIONS = {".xlsx", ".xls", ".csv", ".tsv"}

ALIASES = {
    "usage": {
        "subscription_id": ["subscription_id", "subscriptionnumber", "subscription number", "subscriptionname", "subscription", "sub_id"],
        "usage_date": ["startdate", "usagedate", "date", "transactiondate", "usage date", "start date", "yearmonth"],
        "quantity": ["qty", "quantity", "usage", "amount", "usage quantity", "usagereviewamount"],
    },
    "ledger": {
        "subscription_id": ["subscription_id", "subscriptionnumber", "subscription number", "subscriptionname", "subscription", "sub_id"],
        "transaction_date": ["transactiondate", "date", "transaction date", "startdate"],
        "transaction_type": ["prepaidbalancetransactiontype", "transactiontype", "type", "transaction type"],
        "amount": ["amount", "transactionamount", "transaction amount", "qty", "value"],
    },
}


@dataclass
class WorkbookInfo:
    filename: str
    sheets: Dict[str, pd.DataFrame]
    recommendations: Dict[str, Optional[str]]


def _source_name(source: Any, filename: Optional[str] = None) -> str:
    if filename:
        return str(filename)
    if hasattr(source, "name"):
        return str(source.name)
    if isinstance(source, (bytes, bytearray)):
        return "uploaded.xlsx"
    return Path(str(source)).name


def _read_tabular_source(source: Any, filename: Optional[str] = None) -> Dict[str, pd.DataFrame]:
    name = _source_name(source, filename).lower()
    suffix = Path(name).suffix
    if isinstance(source, (bytes, bytearray)):
        source = BytesIO(source)
    if suffix == ".csv":
        return {"CSV": pd.read_csv(source, encoding="utf-8-sig")}
    if suffix == ".tsv":
        return {"TSV": pd.read_csv(source, sep="\t", encoding="utf-8-sig")}
    if suffix == ".xls":
        return pd.read_excel(source, sheet_name=None, engine="xlrd")
    if suffix == ".xlsx":
        return pd.read_excel(source, sheet_name=None, engine="openpyxl")
    raise ValueError(f"Unsupported file type '{suffix or name}'. Supported types: .xlsx, .xls, .csv, .tsv")


def _norm_header(value: Any) -> str:
    return "".join(ch for ch in str(value).strip().lower() if ch.isalnum())


def detect_columns(df: pd.DataFrame, kind: str) -> Dict[str, Optional[str]]:
    """Return canonical field -> source column, using normalized aliases."""
    # Preserve alias order: source-specific preferred columns such as QTY must
    # win over optional columns such as USAGEREVIEWAMOUNT when both exist.
    aliases = {key: [_norm_header(a) for a in values] for key, values in ALIASES[kind].items()}
    normalized = {_norm_header(col): col for col in df.columns}
    return {canonical: next((normalized[item] for item in options if item in normalized), None) for canonical, options in aliases.items()}


def recommend_sheet(sheets: Dict[str, pd.DataFrame], kind: str) -> Optional[str]:
    best_name, best_score = None, -1
    for name, df in sheets.items():
        mapping = detect_columns(df, kind)
        score = sum(value is not None for value in mapping.values())
        if score > best_score or (score == best_score and best_name is None):
            best_name, best_score = name, score
    return best_name


def inspect_workbook(source: Any, kind: str, filename: Optional[str] = None) -> WorkbookInfo:
    resolved_name = _source_name(source, filename)
    sheets = _read_tabular_source(source, resolved_name)
    return WorkbookInfo(filename=resolved_name, sheets=sheets, recommendations={kind: recommend_sheet(sheets, kind)})


def apply_mapping(df: pd.DataFrame, mapping: Dict[str, str], kind: str) -> pd.DataFrame:
    required = list(ALIASES[kind])
    missing = [field for field in required if not mapping.get(field) or mapping[field] not in df.columns]
    if missing:
        raise ValueError(f"Missing required mappings: {', '.join(missing)}")
    return df.rename(columns={mapping[field]: field for field in required}).copy()


def normalize_usage(df: pd.DataFrame) -> pd.DataFrame:
    return df[["subscription_id", "usage_date", "quantity"]].copy()


def normalize_ledger(df: pd.DataFrame) -> pd.DataFrame:
    return df[["subscription_id", "transaction_date", "transaction_type", "amount"]].copy()
