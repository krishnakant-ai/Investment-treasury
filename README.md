# NK Kothari · SmartTreasury

A web dashboard that matches incoming **receivables** against outgoing **payables**, decides where idle cash should be parked until it is needed, and plans **overdraft (OD) bridges** when a payment falls due before the money arrives.

## Features

- **Payable coverage:** each payable is matched to the receivable that lands closest before its (buffered) due date. Idle days are routed to Savings, Liquid Fund, Liquid Bonds or Neo Yield Enhancer, and the interest earned is estimated.
- **Receivable surplus:** money left over after funding payables is routed to an instrument until the investment horizon.
- **OD schedule:** gaps are bridged with an overdraft repaid by the next receivable inside the OD window, with interest and repayment entries.
- **Strategy:** Aggressive (≥50% probability, 2 WD buffer), Conservative (≥75%, 5 WD) or Auto (based on OD limit vs. average monthly outflow).
- **Cash runway chart** showing the running balance over time.
- **Reminders (🔔):** payments to make and money to receive within the next N days, overdue receipts, and optional desktop notifications while the page is open.
- **Light and dark themes** (◐ button), Excel download of all results.

## Payment probability from client history

Instead of guessing each receivable's Probability, the app can learn it from how the client paid before.

- Past paid invoices go in the **History** tab (Ref, Party, Amount, Expected Date, Actual Date). Rows in the Data tab with an Actual Date also count.
- For each client, a payment is **on time** if it arrived within the grace period (default 3 working days) after the expected date.
- **Calculated probability = (on-time + 1) ÷ (invoices + 2).** Example: Mr. X was expected to pay on 5-Jan-2027 but paid on 15-Jan-2027 (8 working days late). With that one late payment his probability is (0 + 1) ÷ (1 + 2) = 33%.
- Pending invoices can also be planned on the expected date **plus the client's typical (median) delay**.
- **Leave Probability blank** to use the calculated value. **Type a value** to override it. A new client with no history uses your typed value (or 50% if blank).
- The **Client reliability** tab shows every client's on-time rate, delays and probability, and which probability was used for each invoice.

All of these can be switched or tuned under *Matcher settings*.

## Data format

Data tab, one row per item. **Positive Amount = receivable, negative Amount = payable.**

| Column | Meaning |
|---|---|
| Ref | Unique id, e.g. INV-001 / PAY-001 |
| Party | Customer or vendor |
| Amount | ₹; receivable positive, payable negative |
| Date | Expected date (receivable) or due date (payable) |
| Actual Date | Receivables only: when money was received |
| Probability | Receivables only: 0–1. Blank = calculate from client history |
| Priority | Payables only: 1 High, 2 Medium, 3 Low |
| Type | Auto-filled |

## Run locally

```bash
pip install -r requirements.txt
python server.py
```

Open http://localhost:8000. Demo data and file upload work immediately.

### Google sign-in (optional)

1. In Google Cloud, create an OAuth client of type **Web application**.
2. Add the redirect URI `http://localhost:8000/oauth2callback` (and your live address, see below).
3. Download the JSON and save it next to `server.py` as `oauth_client.json`. This file is git-ignored. Never commit it.
4. To let anyone with your link sign up, set the OAuth consent screen to **In production** (in *Testing* mode only listed test users can sign in).

On first sign-in a sheet is created automatically in the user's own Google Drive with a **Data** tab and a **History** tab.

## Deploy (for example on Render.com)

| Setting | Value |
|---|---|
| Build command | `pip install -r requirements.txt` |
| Start command | `gunicorn server:app` |

Environment variables:

| Name | Value |
|---|---|
| `GOOGLE_CLIENT_ID` | from your OAuth client |
| `GOOGLE_CLIENT_SECRET` | from your OAuth client |
| `OAUTH_REDIRECT` | `https://<your-app>.onrender.com/oauth2callback` (also add it in Google Cloud) |
| `SECRET_KEY` | a long random string |

Streamlit Community Cloud cannot host this app, because it is no longer a Streamlit app.

## Project layout

| File | Purpose |
|---|---|
| `server.py` | Flask server: Google sign-in and the `/api/run` and `/api/export` endpoints |
| `engine.py` | Matching, routing, OD and client-reliability logic (no UI code) |
| `google_io.py` | Sheet schema, Google sign-in, sheet read/write |
| `static/index.html` | The whole interface (HTML, CSS and JavaScript) |
| `static/logo.png`, `static/coin.png` | NK Kothari logo |

## Notes

- Desktop notifications only appear while the page is open in a browser tab.
- The holiday calendar in `engine.py` covers 2026 (`HOLIDAYS_2026`) and 2027 (`HOLIDAYS_2027`); the default horizon is 31-Dec-2027. The 2027 list is tentative until RBI / NSE publish theirs: check the dates marked (?). For 2028, add a `HOLIDAYS_2028` list to `HOLIDAYS` and move the horizon.
