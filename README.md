# SmartTreasury — Investment & Treasury Matcher

A Streamlit dashboard that matches incoming **receivables** against outgoing **payables**, decides where idle cash should be parked until it's needed, and plans **overdraft (OD) bridges** when a payment falls due before the money arrives.

## What it does

- **Payable coverage (A):** each payable is matched to the receivable that lands closest before its (buffered) due date. Idle days are routed to Savings, Liquid Fund, Liquid Bonds or Neo Yield Enhancer based on working days and amount, and the interest earned is estimated.
- **Receivable surplus (B):** money left over after funding payables is routed to an instrument until the investment horizon.
- **OD schedule (C):** gaps are bridged with an overdraft repaid by the next receivable inside the OD window; interest and auto-generated repayment entries are shown.
- **Strategy:** Aggressive (≥50% probability, 2 WD buffer), Conservative (≥75%, 5 WD) or Auto (picks based on OD limit vs. average monthly outflow).
- Results download as an Excel workbook.

## Data format

One sheet, one row per item. **Positive Amount = receivable, negative Amount = payable.**

| Column | Meaning |
|---|---|
| Ref | Unique id, e.g. INV-001 / PAY-001 |
| Party | Customer or vendor |
| Amount | ₹; receivable positive, payable negative |
| Date | Expected date (receivable) or due date (payable) |
| Actual Date | Receivables only: when money was received |
| Probability | Receivables only: 0–1 |
| Priority | Payables only: 1 High, 2 Medium, 3 Low |
| Type | Auto-filled |

## Data sources

1. **Demo data** — built-in sample, no setup.
2. **Upload CSV / Excel** with the columns above.
3. **My Google account** — sign in and a sheet is created in your own Drive.

## Run locally

```bash
pip install -r requirements.txt
streamlit run App.py
```

For Google sign-in, create an OAuth client (type *Web application*) in Google Cloud with redirect URI `http://localhost:8501/`, download the JSON and save it next to `App.py` as `oauth_client.json`. This file is git-ignored — never commit it.

## Deploy (Streamlit Community Cloud)

Add to the app's Secrets:

```toml
[google_oauth]
client_id = "....apps.googleusercontent.com"
client_secret = "..."
redirect_uri = "https://<your-app>.streamlit.app/"
```

## Project layout

| File | Purpose |
|---|---|
| `App.py` | Streamlit UI |
| `engine.py` | Matching, routing and OD logic (no UI code) |
| `google_io.py` | Sheet schema, Google sign-in, sheet read/write |

## Notes

The holiday calendar (`HOLIDAYS_2026`) and default horizon (31-Dec-2026) in `engine.py` are for 2026 — update them for later years.
