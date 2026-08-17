"""Excel, HTML, and JSON report generation."""
from __future__ import annotations

import html
import json
from pathlib import Path
from typing import Any, Dict

import pandas as pd


def _json_default(value: Any):
    if hasattr(value, "isoformat"):
        return value.isoformat()
    raise TypeError(f"Not JSON serializable: {type(value)}")


def json_bytes(result: Dict[str, Any]) -> bytes:
    return json.dumps(result, indent=2, default=_json_default).encode("utf-8")


def _status(result: Dict[str, Any]) -> str:
    return "PASS" if result["statuses"]["overall"] == "PASS" else "FAIL"


def html_report(result: Dict[str, Any]) -> str:
    statuses = result["statuses"]
    metrics = result["metrics"]
    detail = pd.DataFrame(result["monthly_detail"])
    exc = pd.DataFrame(result["exceptions"])
    status_rows = "".join(f"<tr><td>{html.escape(k.replace('_', ' ').title())}</td><td class='{str(v).lower()}'>{html.escape(str(v))}</td></tr>" for k, v in statuses.items())
    metric_rows = "".join(f"<tr><td>{html.escape(k.replace('_', ' ').title())}</td><td>{html.escape(str(v))}</td></tr>" for k, v in metrics.items())
    contract = pd.DataFrame(result["contract_years"])
    return f"""<!doctype html><html><head><meta charset='utf-8'><title>Prepaid Balance Reconciliation</title><style>
    body{{font-family:Arial,sans-serif;margin:32px;color:#17212b}} h1{{color:#123b5d}} h2{{border-bottom:2px solid #d9e2ec;padding-bottom:6px}} table{{border-collapse:collapse;width:100%;margin:12px 0 24px}} th,td{{border:1px solid #d9e2ec;padding:7px;text-align:left;font-size:12px}} th{{background:#edf4f8}} .pass{{color:#0a7d32;font-weight:700}} .fail{{color:#b42318;font-weight:700}} .warn{{color:#a15c00;font-weight:700}} .card{{display:inline-block;vertical-align:top;border:1px solid #d9e2ec;border-radius:8px;padding:12px;margin:4px;width:21%;min-height:54px}} pre{{white-space:pre-wrap;background:#f6f8fa;padding:12px;border-radius:6px}}</style></head><body>
    <h1>Prepaid Balance Reconciliation</h1><p><b>Subscription:</b> {html.escape(str(result.get('subscription_id')))} &nbsp; <b>Period:</b> {html.escape(str(result['period']))} &nbsp; <b>Run:</b> {html.escape(str(result['calculation_timestamp']))}</p>
    <h2>Executive Summary</h2><div>{''.join(f"<div class='card'><b>{html.escape(k.replace('_',' ').title())}</b><br><span class='{str(v).lower()}'>{html.escape(str(v))}</span></div>" for k,v in statuses.items())}</div>
    <h3>Status by Dimension</h3><table><tr><th>Dimension</th><th>Status</th></tr>{status_rows}</table>
    <h3>Key Metrics</h3><table><tr><th>Metric</th><th>Value</th></tr>{metric_rows}</table>
    <h2>Contract-Year Assumptions</h2>{contract.to_html(index=False, escape=True)}
    <h2>AddOn Assumptions</h2><pre>{html.escape(json.dumps(result['addon_by_year'], indent=2))}</pre>
    <h2>Exception Timeline</h2><pre>{html.escape(json.dumps(result['exception_timeline'], indent=2))}</pre>
    <h2>Pull-Forward Source-Year Analysis</h2><p><b>Expected by source year:</b> {html.escape(json.dumps(result['pull_forward_event_check']['expected_by_source_year']))}</p><p><b>Missing by source year:</b> {html.escape(json.dumps(result['pull_forward_event_check']['missing_by_source_year']))}</p>
    <h2>Exceptions</h2>{exc.to_html(index=False, escape=True) if not exc.empty else '<p>No exceptions.</p>'}
    <h2>Full Month-by-Month Detail</h2>{detail.to_html(index=False, escape=True)}
    <h2>Grand-Total Invariant Check</h2><pre>{html.escape(json.dumps(result['totals'], indent=2))}</pre>
    <h2>Calculation Assumptions and Data-Quality Warnings</h2><pre>{html.escape(json.dumps({'assumptions': result['assumptions'], 'warnings': result['data_quality_warnings']}, indent=2))}</pre>
    </body></html>"""


def excel_bytes(result: Dict[str, Any]) -> bytes:
    path = Path("/tmp/prepaid_balance_reconciliation_report.xlsx")
    with pd.ExcelWriter(path, engine="openpyxl") as writer:
        pd.DataFrame([{"subscription_id": result.get("subscription_id"), **result["statuses"], **result["metrics"]}]).to_excel(writer, sheet_name="Executive Summary", index=False)
        pd.DataFrame(result["contract_years"]).to_excel(writer, sheet_name="Contract Years", index=False)
        pd.DataFrame([{"year": k, "addon_amount": v} for k, v in result["addon_by_year"].items()]).to_excel(writer, sheet_name="AddOn Assumptions", index=False)
        pd.DataFrame([result["exception_timeline"]]).to_excel(writer, sheet_name="Exception Timeline", index=False)
        pd.DataFrame([{"source_year": k, "expected": v, "missing": result["pull_forward_event_check"]["missing_by_source_year"].get(k, 0)} for k, v in result["pull_forward_event_check"]["expected_by_source_year"].items()]).to_excel(writer, sheet_name="PF Source Years", index=False)
        pd.DataFrame(result["exceptions"]).to_excel(writer, sheet_name="Exceptions", index=False)
        pd.DataFrame(result["monthly_detail"]).to_excel(writer, sheet_name="Monthly Detail", index=False)
        pd.DataFrame([result["totals"]]).to_excel(writer, sheet_name="Invariant Check", index=False)
        pd.DataFrame(result["data_quality_warnings"]).to_excel(writer, sheet_name="Data Quality", index=False)
    return path.read_bytes()
