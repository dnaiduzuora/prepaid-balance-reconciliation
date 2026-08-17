"""Streamlit UI for Prepaid Balance Reconciliation."""
from __future__ import annotations

import json
from io import BytesIO
from typing import Any, Dict, List

import pandas as pd
import plotly.express as px
import streamlit as st

from file_parser import ALIASES, apply_mapping, detect_columns, inspect_workbook
from reconciliation_engine import reconcile
from report_generator import excel_bytes, html_report, json_bytes
from validation import derive_contract_years_from_ledger, normalize_subscription_id, validate_ledger, validate_mapping, validate_usage, validate_years

st.set_page_config(page_title="Prepaid Balance Reconciliation", page_icon="💳", layout="wide")

STEPS = ["Upload files", "Map columns", "Select subscription", "Confirm contract years", "Confirm AddOn", "Run reconciliation", "Review results", "Export report"]


def init_state():
    defaults = {"step": 0, "usage_info": None, "ledger_info": None, "usage_mapping": {}, "ledger_mapping": {}, "usage": None, "ledger": None, "years": None, "addon_mode": None, "addon_values": {}, "confirmed_years": False, "confirmed_addon": False, "selected_subscription": None, "result": None, "audit": {}}
    for key, value in defaults.items():
        st.session_state.setdefault(key, value)


def status_badge(label: str, status: str):
    color = {"PASS": "#0a7d32", "FAIL": "#b42318"}.get(status, "#a15c00")
    st.markdown(f"<div style='border:1px solid #d9e2ec;border-left:6px solid {color};border-radius:6px;padding:10px;margin:4px 0'><b>{label}</b><br><span style='color:{color};font-weight:700'>{status}</span></div>", unsafe_allow_html=True)


def progress_nav():
    st.sidebar.title("Prepaid Balance Reconciliation")
    st.sidebar.caption("Deterministic model; user-confirmed assumptions")
    for i, label in enumerate(STEPS):
        icon = "✅" if i < st.session_state.step else ("▶️" if i == st.session_state.step else "○")
        st.sidebar.write(f"{icon} {i + 1}. {label}")


def upload_step():
    st.header("Step 1 — Upload files")
    st.info("Usage Excel is required. A Zuora prepaid balance / billing ledger file is strongly preferred. A commitments file is optional when years cannot be derived from PREPAYMENT rows.")
    usage_file = st.file_uploader("Usage file (.xlsx, .xls, .csv, or .tsv) — required", type=["xlsx", "xls", "csv", "tsv"], key="usage_upload")
    ledger_file = st.file_uploader("Zuora prepaid balance or billing ledger (.xlsx, .xls, .csv, or .tsv) — strongly preferred", type=["xlsx", "xls", "csv", "tsv"], key="ledger_upload")
    commitments_file = st.file_uploader("Optional contract-year commitments file", type=["xlsx", "xls", "csv", "tsv"], key="commitments_upload")
    if usage_file:
        try:
            st.session_state.usage_info = inspect_workbook(usage_file, "usage")
            st.session_state.usage_info.filename = usage_file.name
            st.success(f"{usage_file.name}: {sum(len(df) for df in st.session_state.usage_info.sheets.values())} total row(s); worksheets: {', '.join(st.session_state.usage_info.sheets)}")
        except Exception as exc:
            st.error(f"Could not read usage workbook: {exc}")
    if ledger_file:
        try:
            st.session_state.ledger_info = inspect_workbook(ledger_file, "ledger")
            st.session_state.ledger_info.filename = ledger_file.name
            st.success(f"{ledger_file.name}: {sum(len(df) for df in st.session_state.ledger_info.sheets.values())} total row(s); worksheets: {', '.join(st.session_state.ledger_info.sheets)}")
        except Exception as exc:
            st.error(f"Could not read ledger workbook: {exc}")
    if commitments_file:
        st.session_state.commitments_bytes = commitments_file.getvalue()
        st.session_state.commitments_filename = commitments_file.name
        st.session_state.audit_commitments_filename = commitments_file.name
    if st.session_state.usage_info and st.button("Continue to column mapping", type="primary"):
        st.session_state.step = 1
        st.rerun()


def mapping_step():
    st.header("Step 2 — Detect and map columns")
    usage_info = st.session_state.usage_info
    usage_sheet = st.selectbox("Usage worksheet", list(usage_info.sheets), index=list(usage_info.sheets).index(usage_info.recommendations["usage"]))
    usage_df = usage_info.sheets[usage_sheet]
    if usage_df.empty:
        st.warning("Selected usage worksheet is empty. Choose a worksheet containing usage rows.")
    st.session_state.usage_sheet = usage_sheet
    st.caption(f"Recommended worksheet contains {len(usage_df)} row(s). Detected mapping is editable.")
    usage_detected = detect_columns(usage_df, "usage")
    usage_mapping = {}
    for field, aliases in ALIASES["usage"].items():
        options = [""] + list(usage_df.columns)
        default = options.index(usage_detected.get(field)) if usage_detected.get(field) in options else 0
        usage_mapping[field] = st.selectbox(f"Usage — {field}", options, index=default, key=f"usage_map_{field}")
    ledger_df = None
    if st.session_state.ledger_info:
        ledger_info = st.session_state.ledger_info
        ledger_sheet = st.selectbox("Ledger worksheet", list(ledger_info.sheets), index=list(ledger_info.sheets).index(ledger_info.recommendations["ledger"]))
        ledger_df = ledger_info.sheets[ledger_sheet]
        if ledger_df.empty:
            st.warning("Selected ledger worksheet is empty. Choose a worksheet containing ledger rows.")
        st.session_state.ledger_sheet = ledger_sheet
        st.caption(f"Ledger worksheet contains {len(ledger_df)} row(s).")
        ledger_detected = detect_columns(ledger_df, "ledger")
        ledger_mapping = {}
        for field in ALIASES["ledger"]:
            options = [""] + list(ledger_df.columns)
            default = options.index(ledger_detected.get(field)) if ledger_detected.get(field) in options else 0
            ledger_mapping[field] = st.selectbox(f"Ledger — {field}", options, index=default, key=f"ledger_map_{field}")
    else:
        ledger_mapping = {}
        st.warning("No ledger file uploaded. You will need to provide contract-year assumptions manually.")
    mapping_preview = [{"file": "Usage", "canonical_field": field, "selected_column": usage_mapping[field]} for field in usage_mapping]
    mapping_preview += [{"file": "Ledger", "canonical_field": field, "selected_column": ledger_mapping[field]} for field in ledger_mapping]
    st.caption("Editable controls above; audit view of the current mapping")
    st.dataframe(pd.DataFrame(mapping_preview), use_container_width=True, hide_index=True)
    if st.button("Validate mappings and continue", type="primary"):
        missing = validate_mapping(usage_mapping, ALIASES["usage"]) + validate_mapping(ledger_mapping, ALIASES["ledger"]) if ledger_df is not None else validate_mapping(usage_mapping, ALIASES["usage"])
        if missing:
            st.error("Missing required mappings: " + ", ".join(missing))
            return
        try:
            usage_norm = apply_mapping(usage_df, usage_mapping, "usage")
            usage_valid, usage_rejected, usage_warnings = validate_usage(usage_norm)
            ledger_valid = ledger_rejected = pd.DataFrame()
            ledger_warnings = []
            if ledger_df is not None:
                ledger_norm = apply_mapping(ledger_df, ledger_mapping, "ledger")
                ledger_valid, ledger_rejected, ledger_warnings = validate_ledger(ledger_norm)
            st.session_state.usage = usage_valid
            st.session_state.usage_rejected = usage_rejected
            st.session_state.usage_warnings = usage_warnings
            st.session_state.ledger = ledger_valid
            st.session_state.ledger_rejected = ledger_rejected
            st.session_state.ledger_warnings = ledger_warnings
            st.session_state.usage_mapping = usage_mapping
            st.session_state.ledger_mapping = ledger_mapping
            st.session_state.audit.update({"uploaded_filenames": {"usage": usage_info.filename, "ledger": getattr(st.session_state.ledger_info, "filename", None)}, "selected_worksheets": {"usage": usage_sheet, "ledger": getattr(st.session_state, "ledger_sheet", None)}, "column_mappings": {"usage": usage_mapping, "ledger": ledger_mapping}})
            st.session_state.step = 2
            st.rerun()
        except Exception as exc:
            st.error(str(exc))
    for label, key in [("Rejected usage rows", "usage_rejected"), ("Rejected ledger rows", "ledger_rejected")]:
        rejected = st.session_state.get(key)
        if rejected is not None and len(rejected):
            st.warning(label)
            st.dataframe(rejected, use_container_width=True)
    for warning in st.session_state.get("usage_warnings", []) + st.session_state.get("ledger_warnings", []):
        st.warning(warning)


def derive_years_from_ledger() -> List[Dict[str, Any]]:
    return derive_contract_years_from_ledger(
        st.session_state.ledger,
        st.session_state.get("selected_subscription"),
    )


def derive_years_from_commitments_file() -> List[Dict[str, Any]]:
    raw = st.session_state.get("commitments_bytes")
    if not raw:
        return []
    try:
        filename = str(st.session_state.get("commitments_filename", "")).lower()
        if filename.endswith(".csv"):
            sheets = {"CSV": pd.read_csv(BytesIO(raw), encoding="utf-8-sig")}
        elif filename.endswith(".tsv"):
            sheets = {"TSV": pd.read_csv(BytesIO(raw), sep="\t", encoding="utf-8-sig")}
        else:
            sheets = pd.read_excel(BytesIO(raw), sheet_name=None)
        frame = next((df for df in sheets.values() if not df.empty), None)
        if frame is None:
            return []
        normalized = {"".join(ch for ch in str(col).lower() if ch.isalnum()): col for col in frame.columns}
        def pick(*names):
            return next((normalized["".join(ch for ch in name.lower() if ch.isalnum())] for name in names if "".join(ch for ch in name.lower() if ch.isalnum()) in normalized), None)
        idx_col, start_col, end_col, commitment_col = pick("index", "year", "contractyear"), pick("start", "startdate"), pick("end", "enddate"), pick("commitment", "amount")
        if not all([idx_col, start_col, commitment_col]):
            return []
        rows = []
        for row in frame.itertuples(index=False):
            values = row._asdict()
            end_value = values.get(end_col) if end_col else None
            rows.append({"index": int(values[idx_col]), "start": str(pd.Timestamp(values[start_col]).date()), "end": (None if pd.isna(end_value) else str(pd.Timestamp(end_value).date())), "commitment": float(values[commitment_col]), "source_ledger_transaction": "Uploaded commitments workbook"})
        return rows
    except Exception as exc:
        st.warning(f"Could not derive contract years from the commitments workbook: {exc}")
        return []


def years_step():
    st.header("Step 3 — Select subscription and confirm contract years")
    usage = st.session_state.usage
    subscriptions = sorted({normalize_subscription_id(value) for value in usage["subscription_id"].dropna() if normalize_subscription_id(value)}) if usage is not None else []
    if not subscriptions:
        st.error("No subscription IDs were found in the valid usage rows.")
        return
    selected = st.selectbox("Select exactly one subscription", subscriptions, index=subscriptions.index(st.session_state.selected_subscription) if st.session_state.selected_subscription in subscriptions else 0, key="subscription_select")
    st.session_state.selected_subscription = selected
    sub_usage = usage[usage["subscription_id"].map(normalize_subscription_id).eq(normalize_subscription_id(selected))]
    st.metric("Usage rows", len(sub_usage))
    c1, c2, c3 = st.columns(3)
    c1.metric("Usage date range", f"{sub_usage.usage_date.min().date()} to {sub_usage.usage_date.max().date()}")
    c2.metric("Total usage quantity", f"{sub_usage.quantity.sum():,.2f}")
    c3.metric("Ledger rows", int(len(st.session_state.ledger[st.session_state.ledger.subscription_id.map(normalize_subscription_id).eq(normalize_subscription_id(selected))])) if st.session_state.ledger is not None else 0)
    derived = st.session_state.years or derive_years_from_ledger() or derive_years_from_commitments_file()
    if derived:
        st.success("Contract years were derived from live PREPAYMENT rows for the selected subscription. Review and explicitly confirm them.")
        final_year = derived[-1]
        if final_year.get("end"):
            st.info(f"The final contract-year end date was inferred as {final_year['end']} from the recurring PREPAYMENT cadence. Review and explicitly confirm this inferred boundary before calculating.")
        else:
            st.warning(f"The final contract-year end date could not be inferred safely. {final_year.get('end_source', 'Enter and confirm the boundary manually.')}")
    else:
        st.warning("Years could not be derived from the ledger. Enter them below or upload a commitments workbook with index, start, end, commitment columns.")
        derived = [{"index": 1, "start": "", "end": "", "commitment": 0.0}]
    edited = st.data_editor(pd.DataFrame(derived), num_rows="dynamic", use_container_width=True, key="years_editor")
    if st.button("Save year assumptions and continue", type="primary"):
        years = edited.to_dict("records")
        for row in years:
            row["end"] = None if row.get("end") in (None, "", "NaT") else row["end"]
        errors = validate_years(years)
        if errors:
            st.error("; ".join(errors))
            return
        st.session_state.years = years
        st.session_state.confirmed_years = False
        st.session_state.step = 3
        st.rerun()


def confirm_years_step():
    st.header("Step 4 — Confirm contract years")
    st.dataframe(pd.DataFrame(st.session_state.years), use_container_width=True)
    st.warning("Please confirm that these contract-year boundaries and commitments are correct. Financial results are based on these user-confirmed assumptions.")
    col1, col2 = st.columns(2)
    if col1.button("Confirm contract years", type="primary"):
        st.session_state.confirmed_years = True
        st.session_state.step = 4
        st.rerun()
    if col2.button("Edit contract years"):
        st.session_state.step = 2
        st.rerun()


def addon_step():
    st.header("Step 5 — Confirm recurring AddOn")
    choice = st.radio("Is there a recurring AddOn drawdown for this subscription?", ["No recurring AddOn", "Same AddOn amount every year", "Different AddOn amount by contract year"], index=(0 if st.session_state.addon_mode is None else ["No recurring AddOn", "Same AddOn amount every year", "Different AddOn amount by contract year"].index(st.session_state.addon_mode)) )
    values = {}
    if choice == "Same AddOn amount every year":
        amount = st.number_input("Recurring AddOn amount", min_value=0.0, value=float(next(iter(st.session_state.addon_values.values()), 0.0)), step=1.0)
        values = {int(row["index"]): amount for row in st.session_state.years}
    elif choice == "Different AddOn amount by contract year":
        for row in st.session_state.years:
            values[int(row["index"])] = st.number_input(f"Year {row['index']} AddOn amount", min_value=0.0, value=float(st.session_state.addon_values.get(int(row["index"]), 0.0)), step=1.0, key=f"addon_{row['index']}")
    st.dataframe(pd.DataFrame([{"contract_year": row["index"], "addon_amount": values.get(int(row["index"]), 0.0)} for row in st.session_state.years]), use_container_width=True)
    if st.button("Confirm AddOn assumptions and continue", type="primary"):
        st.session_state.addon_mode = choice
        st.session_state.addon_values = values
        st.session_state.confirmed_addon = True
        st.session_state.step = 5
        st.rerun()


def run_step():
    st.header("Step 6 — Run reconciliation")
    if not st.session_state.confirmed_years or not st.session_state.confirmed_addon:
        st.error("Confirm both contract years and AddOn assumptions before calculating.")
        return
    st.write("The calculation is deterministic Python logic. AI assistance is not used for financial calculations.")
    if st.button("Run deterministic reconciliation", type="primary"):
        progress = st.progress(0, text="Validating confirmed assumptions…")
        progress.progress(25, text="Applying Cascading LIFO bucket logic…")
        result = reconcile(st.session_state.usage, st.session_state.ledger, st.session_state.years, st.session_state.addon_values, st.session_state.selected_subscription)
        progress.progress(80, text="Comparing monthly and batch ledger activity…")
        st.session_state.result = result
        st.session_state.audit.update({"selected_subscription": st.session_state.selected_subscription, "confirmed_contract_years": st.session_state.years, "confirmed_addon_values": st.session_state.addon_values, "calculation_timestamp": result["calculation_timestamp"], "calculation_result_json": result})
        progress.progress(100, text="Reconciliation complete")
        st.session_state.step = 6
        st.rerun()


def results_step():
    result = st.session_state.result
    st.header("Step 7 — Review results")
    for label, key in [("Model classification", "model_classification"), ("Direct monthly ledger match", "direct_monthly_ledger_match"), ("Batch pull-forward execution", "batch_pull_forward_execution"), ("Overall reconciliation status", "overall")]:
        status_badge(label, result["statuses"][key])
    st.subheader("Key metrics")
    metrics = result["metrics"]
    columns = st.columns(4)
    for idx, (label, value) in enumerate(metrics.items()):
        columns[idx % 4].metric(label.replace("_", " ").title(), f"{value:,.2f}" if isinstance(value, (int, float)) else str(value))
    if not result["totals"]["invariant_passes"]:
        st.error("Grand-total invariant failure: allocated DRAWDOWN + Pull-Forward + BURST does not tie to Usage + AddOn input. Do not treat this run as a valid PASS.")
    st.subheader("Exception timeline")
    st.json(result["exception_timeline"])
    st.subheader("Pull-forward source-year analysis")
    st.dataframe(pd.DataFrame([{"source_year": key, "expected": value, "missing": result["pull_forward_event_check"]["missing_by_source_year"].get(key, 0.0)} for key, value in result["pull_forward_event_check"]["expected_by_source_year"].items()]), use_container_width=True)
    if result["pull_forward_event_check"]["expected_by_source_year"] and result["batch_pull_forward_check"]["actual"] == 0:
        st.warning("All expected source-year components are missing because the ledger PREPAYMENT_ADJUSTMENT total is zero.")
    st.subheader("Monthly detail")
    detail = pd.DataFrame(result["monthly_detail"])
    display_columns = ["usage_month", "contract_year", "total_quantity", "activity", "drawdown_portion", "pull_forward_portion", "pull_forward_source_year", "burst_portion", "addon_amount", "expected_drawdown_posting", "actual_posted_drawdown_magnitude", "absolute_variance", "ledger_status", "classification_status", "issue_type", "explanation"]
    detail_search = st.text_input("Search monthly detail", placeholder="Search month, activity, issue, or explanation")
    filtered_detail = detail[display_columns]
    if detail_search.strip():
        mask = filtered_detail.astype(str).apply(lambda column: column.str.contains(detail_search.strip(), case=False, na=False)).any(axis=1)
        filtered_detail = filtered_detail.loc[mask]
    st.dataframe(filtered_detail, use_container_width=True, height=420)
    st.subheader("Charts")
    monthly = detail.groupby("usage_month", as_index=False)[["total_quantity", "drawdown_portion", "pull_forward_portion", "burst_portion"]].sum()
    st.plotly_chart(px.bar(monthly, x="usage_month", y=["total_quantity", "drawdown_portion", "pull_forward_portion", "burst_portion"], barmode="group", labels={"value": "Amount", "variable": "Measure"}, title="Monthly usage versus calculated allocation"), use_container_width=True)
    buckets = []
    for row in result["monthly_detail"]:
        for year, balance in row["bucket_balances_after"].items():
            buckets.append({"usage_month": row["usage_month"], "contract_year": year, "balance": balance})
    bucket_df = pd.DataFrame(buckets).drop_duplicates(["usage_month", "contract_year"])
    if not bucket_df.empty:
        st.plotly_chart(px.line(bucket_df, x="usage_month", y="balance", color="contract_year", markers=True, title="Prepaid balance remaining by contract year"), use_container_width=True)
    checks = pd.DataFrame(result["month_checks"])
    st.plotly_chart(px.bar(checks, x="usage_month", y=["expected_drawdown_posting", "actual_posted_drawdown_magnitude"], barmode="group", title="Expected versus actual DRAWDOWN ledger postings"), use_container_width=True)
    pf = pd.DataFrame([{"source_year": key, "pull_forward": value} for key, value in result["pull_forward_event_check"]["expected_by_source_year"].items()])
    if not pf.empty:
        st.plotly_chart(px.bar(pf, x="source_year", y="pull_forward", text_auto=True, title="Pull-forward contribution by source year"), use_container_width=True)
    with st.expander("Detailed exception explanations"):
        for exception in result["exceptions"]:
            st.write(exception)
    if st.button("Go to exports", type="primary"):
        st.session_state.step = 7
        st.rerun()


def export_step():
    result = st.session_state.result
    st.header("Step 8 — Export report")
    st.download_button("Download detailed Excel reconciliation", data=excel_bytes(result), file_name="prepaid_balance_reconciliation.xlsx", mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    st.download_button("Download HTML report", data=html_report(result), file_name="prepaid_balance_reconciliation.html", mime="text/html")
    st.download_button("Download JSON calculation result", data=json_bytes(result), file_name="prepaid_balance_reconciliation.json", mime="application/json")
    with st.expander("Calculation assumptions"):
        st.json({"audit": st.session_state.audit, "assumptions": result["assumptions"]})


init_state()
progress_nav()
if st.session_state.step == 0:
    upload_step()
elif st.session_state.step == 1:
    mapping_step()
elif st.session_state.step == 2:
    years_step()
elif st.session_state.step == 3:
    confirm_years_step()
elif st.session_state.step == 4:
    addon_step()
elif st.session_state.step == 5:
    run_step()
elif st.session_state.step == 6:
    results_step()
else:
    export_step()
