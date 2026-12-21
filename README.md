# NK Kothari · SmartTreasury

A web dashboard that matches incoming **receivables** against outgoing **payables**, decides where idle cash should be parked until it is needed, and plans **overdraft (OD) bridges** when a payment falls due before the money arrives.

## Features

- **Payable coverage:** each payable is matched to the receivable that lands closest before its (buffered) due date. Idle days are routed to Savings, Liquid Fund, Liquid Bonds or Neo Yield Enhancer, and the interest earned is estimated.
- **Receivable surplus:** money left over after funding payables is routed to an instrument until the investment horizon.
- **OD schedule:** gaps are bridged with an overdraft repaid by the next receivable inside the OD window, with interest and repayment entries.
- **Strategy:** Aggressive (≥50% probability, 2 WD buffer), Conservative (≥75%, 5 WD) or Auto (based on OD limit vs. average monthly outflow).
- **Graphs** (switch under the chart): *Cash runway* (running balance, including overdraft draws and repayments), *Receivables & payables* per month, and *Earnings* per month (treasury income vs overdraft interest). All are drawn from the current entries in your sheet only.
- **Clear sheet** button empties the Data sheet; saved past payments stay in the app.
- **Investment options** (settings, up to 10): name, rate % p.a., horizon (from / to working days the money is idle) and an optional minimum amount. For each idle amount the highest-rate option that fits is used. Settings are saved for each user in the hidden app folder.
- **Reminders (🔔):** payments to make and money to receive within the next N days, overdue receipts, and optional desktop notifications while the page is open.
- **Light and dark themes** (◐ button), Excel download of all results.

## Payment probability from client history

The app learns each client's Probability from how they paid before, so you don't have to guess it.

- **Upload your past payments once** with *Upload file* (Excel or CSV with Party, Expected Date and Actual Date; Ref and Amount are optional, and common names like Client, Due Date or Received Date are understood). Uploading the same payments again does not create duplicates.
- Past payments are **not** kept in your Data sheet. The app keeps them privately in the **hidden app folder** of the user's own Google Drive: it does not appear in Drive, Sheets or search, and only SmartTreasury can read it. Download or clear it from the panel.
- When you enter an **Actual Date** for a receivable in the Data sheet, that payment is added to the saved history automatically.
- A payment is **on time** if it arrived within the grace period (default 3 working days) after the expected date.
- **Probability = share of past payments made on time, with recent payments counting more.** The newest payment counts fully, the one before 85%, the one before that 85% of 85%, and so on, so the probability rises after on-time payments and falls after late ones. Example: Mr. X was at 56% (6 of 11 on time); after two on-time payments he is at 70%, after one more late payment 58%. Choose *Recent payments count more → No* to use the plain share (8 of 10 on time = 80%).
- Enter an **Actual Date** in the sheet when a client pays; the next time the app loads (or you click **Refresh**) the payment joins the client's history and the probability in the sheet updates.
- The **Auto Probability** column of the Data sheet is a live formula: as soon as you type a client's name on a receivable row, it shows that client's probability (looked up in a hidden *Client Probability* tab that holds one line per client, not the past payments). To trust a client more or less, **type your own value in Probability**; it overrides Auto Probability. Clear it to go back to the automatic value. A new client with no history uses your typed value, or 50% if left blank.
- Pending invoices can also be planned on the expected date **plus the client's typical (median) delay**.
- The **Client reliability** tab shows every client's past payments, on-time count, delays and probability; *Probability per invoice* shows which value was used and why.

## Your data: one Google sheet

Each user works with one sheet, **SmartTreasury - Data**, in their own Google Drive. It starts empty, with no example rows.

- **You type** your current receivables and payables in the sheet, then click **Refresh**.
- **Upload file** is only for **past payments**. They are saved in the app (not in the sheet) and used for each client's probability; rows without an Actual Date, and payables, are left out. An upload never changes the sheet.
- A *History* tab found in the Data sheet is taken into the app and then removed from the sheet. Example rows from older versions are removed automatically.
- **Open my Google Sheet** opens it in a new tab.

## Data format

One tab, **Entries**, one row per item (see *Two dashboards, one Google sheet* below for every column). Amounts are always positive; the **Type** column (Receivable / Payable / Asset) decides whether money comes in or goes out.

## Run locally

```bash
pip install -r requirements.txt
python server.py
```

Open http://localhost:8000 and sign in with Google (set up below). There is no demo data: every user works only with their own data.

### Google sign-in (optional)

1. In Google Cloud, create an OAuth client of type **Web application**.
2. Add the redirect URI `http://localhost:8000/oauth2callback` (and your live address, see below).
3. Download the JSON and save it next to `server.py` as `oauth_client.json`. This file is git-ignored. Never commit it.
4. To let anyone with your link sign up, set the OAuth consent screen to **In production** (in *Testing* mode only listed test users can sign in).

On first sign-in a **SmartTreasury - Data** sheet is created automatically in the user's own Google Drive. Past payments are kept in the hidden Drive app folder (permission `drive.appdata`). Past payments from older versions (a History tab, or a visible *SmartTreasury - Client History* sheet) are moved there automatically on first use, and the old visible sheet is moved to the Drive bin. Users who signed in before this change are asked to sign in once more to grant the new permission.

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
| `server.py` | Flask server: Google sign-in, `/api/run`, `/api/export` and the `/api/history` endpoints for saved past payments |
| `engine.py` | Matching, routing, OD and client-reliability logic (no UI code) |
| `google_io.py` | Sheet schema, Google sign-in, sheet read/write |
| `static/index.html` | The whole interface (HTML, CSS and JavaScript) |
| `static/logo.png`, `static/coin.png` | NK Kothari logo |

## Notes

- Desktop notifications only appear while the page is open in a browser tab.
- The holiday calendar in `engine.py` covers 2026 (`HOLIDAYS_2026`) and 2027 (`HOLIDAYS_2027`); the default horizon is 31-Dec-2027. The 2027 list is tentative until RBI / NSE publish theirs: check the dates marked (?). For 2028, add a `HOLIDAYS_2028` list to `HOLIDAYS` and move the horizon.

## Logins (no Gmail sign-in for clients)

| Website | Who logs in | How |
|---|---|---|
| **smarttreasury-planner.onrender.com** (SmartTreasury) | Clients | **Create account** with their name, Gmail, a User ID and password. Their Google sheet is created automatically in the advisor's Drive and shared with that Gmail (edit access). Then they log in with User ID + password. |
| **investment-treasury.onrender.com** (Investment Treasury) | NK Kothari only | `ADMIN_USER` (default `admin`) + `ADMIN_PASSWORD`. Pick any client from the list to see their full dashboard, change products and give recommendations. Clients can never log in here. |

- **Passwords** are stored only as salted hashes, in a hidden file of the advisor's Google Drive app folder (`smarttreasury_accounts.json`). Clients change their password from their menu. If a client forgets it, the admin presses **Reset password** and sends the temporary one; the client must choose a new password at the next login. The admin can change the admin password from **Change my password** (it then replaces `ADMIN_PASSWORD`). Eight wrong passwords in 15 minutes lock that login for 15 minutes.
- **Google**: the admin connects ONE Google account once (**Clients → Connect Google Drive**). The page then shows a token once: save it as `GOOGLE_REFRESH_TOKEN` in **both** Render services. Every client sheet, past-payments file and settings file lives in that account. Each client's sheet has **only the Entries tab**. Products, past payments and settings are kept by SmartTreasury in hidden files of the advisor's Drive app folder; older sheets lose their Products / Client Probability / Reminders / History tabs automatically (their data is kept). SmartTreasury writes the **Auto Probability** column (locked for clients) each time a dashboard refreshes.
- **Sign-up code** (optional, recommended): set `SIGNUP_CODE` on the SmartTreasury service; only people you give the code to can create an account.
- **Switch off** a client to stop their logins (their sheet stays).
- **Add a client yourself** (optional): name, Gmail, User ID, and optionally the link of an existing sheet made by this app; you get a temporary password to send them.

**Past payments**: clients upload them on SmartTreasury (**Your customers' payment record → Upload past payments**, columns Ref, Party, Amount, Expected Date, Actual Date; a blank template can be downloaded there). The advisor can also upload them for a client on Investment Treasury. Each customer's chance of paying on time is worked out from them and shown on the dashboards and in Auto Probability.

**Assets** (Type = Asset in Entries): FD, bond, cash… are only tracked, never used to pay anything. Party = what it is (e.g. *FD - HDFC Bank*), Date = the date to redeem it, Actual Date = the date it was redeemed. A reminder comes **4 days before** the redeem date (dashboards and daily e-mail).

**Render environment**

| Setting | investment-treasury | smarttreasury-planner |
|---|---|---|
| `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, `OAUTH_REDIRECT`, `SECRET_KEY` | ✔ (as before) | ✔ (as before) |
| `ADMIN_PASSWORD` (and optionally `ADMIN_USER`) | ✔ | – |
| `GOOGLE_REFRESH_TOKEN` | ✔ (after connecting Google) | ✔ (same value) |
| `SITE` | – | `client` |
| `SIGNUP_CODE` | – | optional |

## Two dashboards, one Google sheet

The same code runs two websites. Both sign in with Google and read **one tab** in the user's own **SmartTreasury - Data** sheet, so an entry made once shows up in both.

| Website | `SITE` setting | For |
|---|---|---|
| investment-treasury.onrender.com | *(not set)* | **Full dashboard**: matching, overdraft plan, products, client reliability, reminders, e-mail, Excel export |
| smarttreasury-planner.onrender.com | `client` (or `planner`) | **Client dashboard**: read-only view of money invested today, where money is invested (by product), interest earned, receivables, payables and the investment plan |

**The Entries tab** (the only tab you type in) has 8 columns: **Type** (Receivable or Payable), Ref, Party, Amount (always positive), Date (expected / due), **Actual Date** (receivable: money came in; payable: you paid it), Probability (your value, optional) and *Auto Probability* (filled automatically). Older layouts (the Data tab, or the 14-column Entries with Product, Maturity Date, Rate %, Priority, Maturity, Notify On) are converted automatically on the next sign-in; asset rows are dropped. Helper tabs stay hidden: *Products*, *Client Probability* and *Reminders*.

**Surplus (money no payable needs).** Under Products choose **invest for 1, 2, 3, 4, 5, 7 or 10 years**: surplus goes into the best-rate product whose horizon (months) covers that many years. With **Auto** it goes into the highest-rate product for that product's own horizon. Set year products in months (3 years = 36, 5 years = 60, 7 years = 84). Each surplus line in **Investment plan** also has its own **Until** dropdown (Auto or 1–10 years): pick a horizon and the product is chosen automatically; it is saved for that client. Lines kept for a payable are fixed (🔒) to the payable's due date.

**Which receivables count (the reason for the probability).** A receivable not yet received is used to pay payables only if its probability is **50% or more (Aggressive)** or **75% or more (Conservative)**. Its status shows it: **Set off** (it pays payables), **Counted · surplus** (counted, but no payable needs it, so it is invested), **Not counted (below 75%)**, or **Received early / on time / late**.

**How money is planned (one cash pool).** All receipts go into one pool and pay the payables in date order, oldest money first. Money kept for a payable is invested from the day it arrives until that payable's date, in the product whose horizon fits (34 lakh received on 9 Dec, 5,656 due on 11 Dec: 5,656 goes into the 0-month product for 2 days, the next payable's amount until its date, and so on). What no payable needs stays invested until **Plan until**. When the pool is short on a payable's date, the overdraft pays (up to the OD limit) and the next receipts repay it first, with interest.

**Products** (up to 10, edited on the full dashboard): name, **horizon from – to** in months (blank “to” = no limit), rate % p.a., notify days, minimum amount. Example: Liquid Fund 0–6, Fixed Deposit 6–12, Bond 12+.

- **Product picked automatically**: each amount of idle cash goes into the highest-rate product whose horizon range contains the time the money is free (months × 21 working days) and whose minimum amount fits. Money needed in 5 days goes to the 0–6 month product; money free for 8 months to the 6–12 month product. Surplus is free until the **Plan until** date, so that date decides its product; the *Investment plan* tab lists product, amount, from, until and interest.
- **Strategy**: Aggressive (probability ≥ 50%, 2 working-day buffer) or Conservative (≥ 75%, 5 days).
- **Reminders**: money to **redeem** from a product (its *Notify* days before the date the money is needed: Notify 1 on a Liquid Fund needed on the 5th reminds on the 4th), payables due soon or overdue and not marked paid, late receipts. Click a reminder to jump to that row. Shown on the bell, and by **daily e-mail** through a small Google Apps Script in the sheet (*✉ Email* shows the code and 3 steps).

**Render settings**: both services use the same repository, build `pip install -r requirements.txt` and start `gunicorn server:app`, the same `GOOGLE_CLIENT_ID` / `GOOGLE_CLIENT_SECRET`, their own `OAUTH_REDIRECT` and `SECRET_KEY`. The client website also has `SITE=client` (`planner` works too). Both redirect addresses must be listed on the same Google OAuth client.

| File | Purpose |
|---|---|
| `accounts.py` | Client and admin logins, password hashes, the advisor's Google connection, sharing client sheets |
| `planner.py` | Entries and Products tabs, converting older layouts, tracked assets, investment plan, reminders, e-mail script |
| `static/index.html` | Full dashboard (overview graphs: where money is invested, client reliability, how payables are covered; cash runway chart) |
| `static/client.html` | SmartTreasury for clients: log in / create account, reminders, portfolio donut, earnings by product, interest by month, assets |
