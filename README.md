# Prepaid Balance Reconciliation

A Streamlit MVP for Zuora Billing and Revenue analysts. It accepts usage and prepaid-balance ledger Excel, CSV, and TSV files, asks for explicit confirmation of contract-year and recurring AddOn assumptions, runs deterministic Cascading LIFO reconciliation logic, and exports auditable Excel, HTML, and JSON results.

## Installation

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

## Run

```bash
streamlit run app.py
```

## Test

```bash
pytest -q
```

## Input files

- `sample_data/usage_sample.xlsx`: usage rows with `SUBSCRIPTION_ID`, `STARTDATE`, and `QTY`.
- `sample_data/ledger_sample.xlsx`: ledger rows with `SubscriptionNumber`, `TransactionDate`, `PrepaidBalanceTransactionType`, and `Amount`.
- The UI supports `.xlsx`, `.xls`, `.csv`, and `.tsv`, multiple worksheets for Excel, alias detection, editable mappings, normalized subscription IDs, adjustment transaction-type variants, and rejected-row reasons.

## Workflow

1. Upload usage, ledger, and optionally commitments files.
2. Select worksheets and confirm/edit detected mappings.
3. Select exactly one subscription.
4. Review derived or manually entered contract years. Live PREPAYMENT rows are filtered to that subscription; PREPAYMENT_CREDIT_BACK offsets are netted by fundid when available. Each year ends at the next live PREPAYMENT start, and the final year is intentionally open-ended (`end = null`) unless you explicitly edit and confirm it. and explicitly confirm boundaries and commitments.
5. Explicitly confirm recurring AddOn behavior and amounts.
6. Run the deterministic reconciliation.
7. Review separate model, direct monthly ledger, and batch pull-forward statuses.
8. Export detailed Excel, HTML, and JSON reports.

## Calculation logic

Each contract year begins with its confirmed commitment. For each AddOn and usage event, the current year’s remaining own bucket is consumed first. Any overflow searches all future years from the last year backward, using available balances before classifying the remainder as BURST. Positive balances roll into the next contract year before that year’s own activity. AddOn is applied as a separate activity before usage. Monthly DRAWDOWN and DRAWDOWN_ADJUSTMENT activity are netted together and compared to the expected posting; pull-forward is compared separately in aggregate to PREPAYMENT_ADJUSTMENT activity and may be batched later than the trigger month.

The application does not use AI for financial calculations. AI-style assistance is limited to deterministic alias suggestions, guided questions in the UI, and explanatory text generated from the calculation result.

## Project structure

```text
app.py
reconciliation_engine.py
file_parser.py
validation.py
report_generator.py
requirements.txt
README.md
sample_data/
  usage_sample.xlsx
  ledger_sample.xlsx
tests/
  test_file_parser.py
  test_reconciliation_engine.py
  test_contract_year_derivation.py
```
