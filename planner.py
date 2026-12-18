"""SmartTreasury Planner: the second dashboard. It uses the SAME Google sheet (SmartTreasury - Data) as the
first one, through two extra tabs:

  Entries   one row per receivable or payable, chosen in the Type column
  Products  up to 10 products: name, horizon range in months, interest rate, notify days, minimum amount

All receipts form one pool of cash that pays the payables in date order; money waiting for a payable is invested
until that payable's date in the product whose horizon fits, and an overdraft covers any shortfall."""
import datetime as dt
import pandas as pd
import google_io as gio

ENTRY_TAB, PRODUCTS_TAB = "Entries", "Products"
TYPES = ["Receivable", "Payable"]
MAX_PRODUCTS = 10
WD_PER_MONTH = 21          # working days in a month, to compare a product's horizon with idle time

ENTRY_COLUMNS = [  # (header, note)
    ("Type", "Receivable or Payable"),
    ("Ref", "Your reference, e.g. INV-101, PAY-7"),
    ("Party", "Client (receivable) or vendor (payable)"),
    ("Amount", "Always a positive amount in INR. Type decides money in or out"),
    ("Date", "Receivable: expected date. Payable: due date"),
    ("Actual Date", "Receivable: the date the money came in. Payable: the date you paid it"),
    ("Probability", "Receivables only: YOUR value, 0 to 1. Leave blank to use Auto Probability"),
    ("Auto Probability", "Filled automatically from the client's past payments (do not edit)"),
]
ENTRY_HEADERS = [c for c, _ in ENTRY_COLUMNS]
PRODUCT_HEADERS = ["Product", "Horizon from (months)", "Rate % p.a.", "Notify (days before)", "Minimum amount (INR lakh)",
                   "Break penalty %", "Horizon to (months)"]

AUTO_PROB = ('=ARRAYFORMULA(IF(A2:A<>"Receivable","",IF(F2:F<>"","Received",'
             "IFERROR(VLOOKUP(TRIM(C2:C),'" + gio.PROB_TAB + "'!A:B,2,FALSE),\"New client\"))))")
AUTO_COL = chr(64 + len(ENTRY_COLUMNS))          # H
OLD_HEADERS = ["Type", "Ref", "Party", "Product", "Amount", "Date", "Maturity Date", "Rate %", "Actual Date", "Probability",
               "Priority", "Auto Probability", "Maturity", "Notify On"]

DEFAULT_PRODUCTS = [  # starting point only: the user edits names, horizons, rates, notify days and penalties on the dashboard
    dict(name="Liquid Fund", months=0, months_to=6, rate=6.0, notify=1, min_lakh=0, penalty=0),
    dict(name="Fixed Deposit", months=6, months_to=12, rate=7.0, notify=5, min_lakh=0, penalty=1),
    dict(name="Bond", months=12, months_to=None, rate=8.0, notify=8, min_lakh=0, penalty=1),
]


# ---------------------------------------------------------------- sheet tabs
def _tab(book, name):
    try: return book.worksheet(name)
    except Exception: return None


def clean_products(raw):
    out = []
    for p in (raw or [])[:MAX_PRODUCTS]:
        name = str(p.get("name") or "").strip()
        try: rate = float(p.get("rate"))
        except (TypeError, ValueError): continue
        if not name: continue
        num = lambda v, d=0: d if v in (None, "") else float(v)
        mt = p.get("months_to")
        mt = None if mt in (None, "") else max(int(float(mt)), 0)
        out.append(dict(name=name[:40], months=max(int(num(p.get("months"))), 0), months_to=mt, rate=rate,
                        notify=max(int(num(p.get("notify"))), 0), min_lakh=max(num(p.get("min_lakh")), 0),
                        penalty=min(max(num(p.get("penalty")), 0), 100)))
    return out


def write_products(book, products):
    t = _tab(book, PRODUCTS_TAB)
    if t is None:
        t = book.add_worksheet(PRODUCTS_TAB, 20, len(PRODUCT_HEADERS))
        try: book.batch_update({"requests": [{"updateSheetProperties": {"properties": {"sheetId": t.id, "hidden": True}, "fields": "hidden"}}]})
        except Exception: pass
    if getattr(t, "col_count", 7) < len(PRODUCT_HEADERS):
        try: t.resize(cols=len(PRODUCT_HEADERS))
        except Exception: pass
    t.batch_clear([f"A1:G{max(t.row_count, 20)}"])
    t.update(values=[PRODUCT_HEADERS] + [[p["name"], p["months"], p["rate"], p["notify"], p["min_lakh"], p.get("penalty", 0),
                                          "" if p.get("months_to") is None else p["months_to"]] for p in products],
             range_name="A1", value_input_option="RAW")
    return t


def read_products(book):
    t = _tab(book, PRODUCTS_TAB)
    if t is None: return None
    vals = t.get_all_values(value_render_option="UNFORMATTED_VALUE")
    return clean_products([dict(name=r[0], months=r[1] if len(r) > 1 else 0, rate=r[2] if len(r) > 2 else None,
                                notify=r[3] if len(r) > 3 else 0, min_lakh=r[4] if len(r) > 4 else 0,
                                penalty=r[5] if len(r) > 5 else 0, months_to=r[6] if len(r) > 6 else None) for r in vals[1:] if r and r[0]])


def open_book(gc, sid=None):
    """The user's SmartTreasury - Data spreadsheet (created in THEIR Drive the first time). -> (book, created?)"""
    book = gio._open(gc, sid, gio.SHEET_NAME)
    if book: return book, False
    return gc.create(gio.SHEET_NAME), True


def ensure_tabs(book, sample_keys=()):
    """One entry tab for both dashboards. Creates Entries + Products, moves rows of the old Data tab into Entries
    (then removes the Data tab). -> (entries worksheet, products, created?, rows moved)"""
    products = read_products(book)
    if products is None:
        products = [dict(p) for p in DEFAULT_PRODUCTS]
        write_products(book, products)
    ws, created, moved = _tab(book, ENTRY_TAB), False, 0
    if ws is None:
        blank = _tab(book, "Sheet1")                 # a brand-new spreadsheet: reuse its first sheet
        if blank is not None and not blank.get_all_values():
            ws = blank; ws.update_title(ENTRY_TAB)
        else:
            ws = book.add_worksheet(ENTRY_TAB, gio.LAST_ROW, len(ENTRY_HEADERS))
        created = True
        ws.update(values=[ENTRY_HEADERS], range_name="A1", value_input_option="RAW")
        try: _format_entries(ws)
        except Exception: pass
    else:
        ws._repaired = _repair_entries(ws, sample_keys)
    old = _tab(book, gio.TAB)                        # the first dashboard's old Data tab
    if old is not None:
        moved = _move_data_tab(old, ws, sample_keys)
        try: book.del_worksheet(old)
        except Exception: pass
    ensure_formulas(ws)
    return ws, products, created, moved


def _fit(ws):
    """Make sure the tab has the full row range."""
    rows = getattr(ws, "row_count", gio.LAST_ROW)
    if rows < gio.LAST_ROW: ws.resize(rows=gio.LAST_ROW)


def _repair_entries(ws, sample_keys=()):
    """An Entries tab with the wrong size or another layout (the Data tab renamed, or the older 14-column Entries
    with Product, Maturity, Rate %, Priority ...): rewrite its rows in the current layout and drop the extra columns."""
    _fit(ws)
    vals = ws.get_all_values(value_render_option="UNFORMATTED_VALUE")
    hdr = [str(h).strip() for h in (vals[0] if vals else [])]
    if hdr[:len(ENTRY_HEADERS)] == ENTRY_HEADERS and not any(str(h).strip() for h in hdr[len(ENTRY_HEADERS):]):
        return 0
    rows = _convert_rows(vals, sample_keys) if len(vals) > 1 else []
    ws.batch_clear([f"A1:{chr(64 + min(max(len(OLD_HEADERS), len(hdr)), 26))}{ws.row_count}"])
    try: ws.spreadsheet.batch_update({"requests": [{"setDataValidation": {"range": {"sheetId": ws.id, "startRowIndex": 0,
                                     "endRowIndex": ws.row_count, "startColumnIndex": 0, "endColumnIndex": getattr(ws, "col_count", 26)}}}]})
    except Exception: pass
    if getattr(ws, "col_count", len(ENTRY_HEADERS)) != len(ENTRY_HEADERS):
        ws.resize(cols=len(ENTRY_HEADERS))             # Product, Maturity Date, Rate %, Priority, Maturity, Notify On go
    ws.update(values=[ENTRY_HEADERS[:-1]] + rows, range_name="A1", value_input_option="USER_ENTERED")
    ws.update(values=[[ENTRY_HEADERS[-1]]], range_name=f"{AUTO_COL}1", value_input_option="RAW")
    try: _format_entries(ws, reset=True)
    except Exception: pass
    return len(rows)


def _convert_rows(vals, sample_keys=()):
    """Rows of any older layout (Ref, Party, Amount +/-, Date, Actual Date, Probability, maybe Type ...). Asset rows go."""
    raw = pd.DataFrame([r + [""] * (len(vals[0]) - len(r)) for r in vals[1:]], columns=[str(h).strip() for h in vals[0]])
    raw = raw.loc[:, ~raw.columns.duplicated()]
    g = lambda r, k: r.get(k) if k in r and str(r.get(k)).strip() != "" else None
    iso = lambda d: d.isoformat() if d else ""
    out = []
    for r in raw.to_dict("records"):
        amt = gio._num(g(r, "Amount"))
        if not amt: continue
        ref, party = str(g(r, "Ref") or "").strip(), str(g(r, "Party") or "").strip()
        if (ref, party.lower(), float(amt)) in sample_keys: continue
        kind = str(g(r, "Type") or "").strip().capitalize()
        if kind == "Asset": continue
        if kind not in TYPES: kind = "Receivable" if amt > 0 else "Payable"
        prob = gio._num(g(r, "Probability"))
        out.append([kind, ref, party, abs(amt), iso(gio._to_date(g(r, "Date"))), iso(gio._to_date(g(r, "Actual Date"))),
                    prob if kind == "Receivable" and prob is not None else ""])
    return out


def _move_data_tab(old, ws, sample_keys):
    raw = gio.load_sheet(old)
    if raw.empty: return 0
    have = {str(r[1]).strip() for r in ws.get_all_values()[1:] if len(r) > 1 and str(r[1]).strip()}
    iso = lambda d: d.isoformat() if d else ""
    rows = []
    for r in raw.to_dict("records"):
        amt = gio._num(r.get("Amount"))
        if not amt: continue
        ref, party = str(r.get("Ref") or "").strip(), str(r.get("Party") or "").strip()
        if (ref, party.lower(), float(amt)) in sample_keys or (ref and ref in have): continue
        prob = gio._num(r.get("Probability"))
        rows.append(["Receivable" if amt > 0 else "Payable", ref, party, abs(amt), iso(gio._to_date(r.get("Date"))),
                     iso(gio._to_date(r.get("Actual Date"))), prob if amt > 0 and prob is not None else ""])
    if rows:
        start = len([v for v in ws.get_all_values() if any(str(x).strip() for x in v[:7])]) + 1
        ws.update(values=rows, range_name=f"A{start}", value_input_option="USER_ENTERED")
    return len(rows)


def ensure_formulas(ws):
    """Auto Probability (column H) is a live formula; put it back if it went missing."""
    _fit(ws)
    try: have = str(ws.acell(f"{AUTO_COL}2", value_render_option="FORMULA").value or "")
    except Exception: have = ""
    if have.replace(" ", "") != AUTO_PROB.replace(" ", ""):
        ws.batch_clear([f"{AUTO_COL}2:{AUTO_COL}{ws.row_count}"])
        ws.update(values=[[AUTO_PROB]], range_name=f"{AUTO_COL}2", value_input_option="USER_ENTERED")


def _format_entries(ws, reset=False):
    sid, last = ws.id, gio.LAST_ROW
    rng = lambda c0, c1=None, r0=1, r1=last: dict(sheetId=sid, startRowIndex=r0, endRowIndex=r1, startColumnIndex=c0, endColumnIndex=c1 or c0 + 1)
    fmt = lambda c0, kind, pat: {"repeatCell": {"range": rng(c0), "cell": {"userEnteredFormat": {"numberFormat": {"type": kind, "pattern": pat}}},
                                                "fields": "userEnteredFormat.numberFormat"}}
    valid = lambda c0, cond, msg: {"setDataValidation": {"range": rng(c0), "rule": {"condition": cond, "strict": True, "inputMessage": msg, "showCustomUi": True}}}
    grey = lambda c0: {"repeatCell": {"range": rng(c0), "cell": {"userEnteredFormat": {"backgroundColor": {"red": .95, "green": .93, "blue": .86}}},
                                      "fields": "userEnteredFormat.backgroundColor"}}
    clear = [{"setDataValidation": {"range": rng(0, len(ENTRY_HEADERS), 1, last)}},      # old rules / formats of a reused tab
             {"repeatCell": {"range": rng(0, len(ENTRY_HEADERS), 1, last), "cell": {"userEnteredFormat": {}},
                             "fields": "userEnteredFormat(numberFormat,backgroundColor,textFormat)"}}] if reset else []
    ws.spreadsheet.batch_update({"requests": clear + [
        {"repeatCell": {"range": rng(0, len(ENTRY_HEADERS), 0, 1), "cell": {"userEnteredFormat": {
            "backgroundColor": {"red": .05, "green": .05, "blue": .05}, "horizontalAlignment": "CENTER",
            "textFormat": {"bold": True, "foregroundColor": {"red": .79, "green": .64, "blue": .15}}}},
            "fields": "userEnteredFormat(backgroundColor,textFormat,horizontalAlignment)"}},
        {"updateSheetProperties": {"properties": {"sheetId": sid, "gridProperties": {"frozenRowCount": 1}}, "fields": "gridProperties.frozenRowCount"}},
        fmt(3, "NUMBER", "#,##0"), fmt(4, "DATE", "dd-mmm-yyyy"), fmt(5, "DATE", "dd-mmm-yyyy"), fmt(6, "PERCENT", "0%"), fmt(7, "PERCENT", "0%"),
        valid(0, {"type": "ONE_OF_LIST", "values": [{"userEnteredValue": t} for t in TYPES]}, "Receivable or Payable"),
        valid(4, {"type": "DATE_IS_VALID"}, "A date"),
        valid(5, {"type": "DATE_IS_VALID"}, "Receivable: date the money came in. Payable: date you paid it"),
        valid(6, {"type": "NUMBER_BETWEEN", "values": [{"userEnteredValue": "0"}, {"userEnteredValue": "1"}]}, "0 to 1, e.g. 0.8"),
        grey(7),
        {"updateDimensionProperties": {"range": {"sheetId": sid, "dimension": "COLUMNS", "startIndex": 0, "endIndex": len(ENTRY_HEADERS)},
                                       "properties": {"pixelSize": 125}, "fields": "pixelSize"}},
    ]})
    for i, (c, note) in enumerate(ENTRY_COLUMNS):
        try: ws.update_note(f"{chr(65 + i)}1", note)
        except Exception: pass


def read_entries(ws) -> pd.DataFrame:
    vals = ws.get_all_values(value_render_option="UNFORMATTED_VALUE")
    if len(vals) < 2: return pd.DataFrame(columns=ENTRY_HEADERS)
    hdr = [str(h).strip() for h in vals[0]]
    rows = [r + [""] * (len(hdr) - len(r)) for r in vals[1:] if any(str(x).strip() for x in r[:7])]
    return pd.DataFrame(rows, columns=hdr).replace("", None) if rows else pd.DataFrame(columns=hdr)


# ---------------------------------------------------------------- entries -> engine inputs
def add_months(d, m):
    y, mo = divmod(d.month - 1 + m, 12)
    y, mo = d.year + y, mo + 1
    last = (dt.date(y + (mo == 12), mo % 12 + 1, 1) - dt.timedelta(days=1)).day
    return dt.date(y, mo, min(d.day, last))


def split_entries(raw: pd.DataFrame, products):
    """-> receivables, payables, assets DataFrames + warnings (one per skipped row)."""
    P = {p["name"].strip().lower(): p for p in products}
    recs, pays, assets, warns = [], [], [], []
    for i, r in (raw.iterrows() if len(raw) else []):
        row = i + 2
        g = lambda k: None if k not in r or r[k] is None or (isinstance(r[k], float) and r[k] != r[k]) or str(r[k]).strip() == "" else r[k]
        kind = str(g("Type") or "").strip().capitalize()
        ref = str(g("Ref") or "").strip() or f"ROW-{row}"
        party = str(g("Party") or "").strip()
        amt, date = gio._num(g("Amount")), gio._to_date(g("Date"))
        if kind not in TYPES:
            warns.append(f"Row {row}: Type must be Receivable or Payable"); continue
        if not amt or not date:
            warns.append(f"Row {row} ({ref}): needs an Amount and a Date"); continue
        amt = abs(amt)
        if kind == "Receivable":
            p = gio._num(g("Probability"))
            if p is not None and p > 1: p = p / 100
            recs.append(dict(ref=ref, party=party or ref, amount=amt, expected_date=date,
                             actual_date=gio._to_date(g("Actual Date")), probability=p))
        else:
            pays.append(dict(ref=ref, party=party or ref, amount=amt, due_date=date, priority=2,
                             paid_date=gio._to_date(g("Actual Date"))))
    cols_r = ["ref", "party", "amount", "expected_date", "actual_date", "probability"]
    return (pd.DataFrame(recs, columns=cols_r), pd.DataFrame(pays, columns=["ref", "party", "amount", "due_date", "priority", "paid_date"]),
            pd.DataFrame(assets, columns=ASSET_COLS), warns)


ASSET_COLS = ["ref", "party", "product", "amount", "start", "maturity", "rate", "interest", "maturity_value",
              "notify_days", "notify_on", "penalty", "used_early", "used_for"]


def asset_inflows(assets: pd.DataFrame) -> pd.DataFrame:
    """Each asset = money in on its maturity date (principal + interest), certain (probability 1)."""
    return pd.DataFrame([dict(ref=a["ref"], party=f"{a['product']} maturity" + (f" ({a['party']})" if a["party"] else ""),
                              amount=a["maturity_value"], expected_date=a["maturity"], actual_date=None, probability=1.0)
                         for a in assets.to_dict("records") if a["maturity_value"] > 0],
                        columns=["ref", "party", "amount", "expected_date", "actual_date", "probability"])


def investment_plan(res, products=()):
    """Where idle cash goes: one line per amount parked in a product (picked by how long the money is free)."""
    out = [dict(product=l["product"], amount=float(l["amount"]), start=l["start"], end=l["end"], rate=l["rate"],
                interest=float(l["interest"]), source=l["source"], purpose=l["purpose"])
           for l in res.get("legs", []) if l["product"] not in ("—", "Not invested") and l["amount"] > 0.5]
    notify = {p["name"]: p["notify"] for p in products}
    for x in out: x["notify"] = notify.get(x["product"], 0)
    return sorted(out, key=lambda x: (x["start"], x["end"], -x["amount"]))


def setoff(base_inflows, assets, pays, run):
    """Use an asset early instead of an overdraft when the overdraft interest is higher than what breaking the
    asset costs (interest lost from the payment date to maturity + the product's break penalty).
    run(inflows) -> engine result. -> (result, assets after use, early-use decisions, inflows used)"""
    assets = assets.copy().reset_index(drop=True)
    early, decisions = [], []
    for _ in range(20):
        inflows = pd.concat([d for d in (base_inflows, asset_inflows(assets), pd.DataFrame(early)) if len(d)] or [base_inflows],
                            ignore_index=True)
        res = run(inflows)
        best = None
        eff = {p["ref"]: p["effective_due"] for p in res["payables"].to_dict("records")} if len(res["payables"]) else {}
        for o in res["od_schedule"].to_dict("records") if len(res["od_schedule"]) else []:
            short, od_cost = float(o["OD principal"] or 0), float(o["OD interest"] or 0)
            due = eff.get(o["Triggered by"]) or o["OD draw date"]          # money must be in hand by the payment buffer date
            if short <= 0 or od_cost <= 0: continue
            for i, a in assets.iterrows():
                if not (a["start"] < due < a["maturity"]) or a["amount"] < 1: continue
                w = min(short, float(a["amount"]))
                lost = w * a["rate"] / 100 * (a["maturity"] - due).days / 365
                pen = w * float(a["penalty"] or 0) / 100
                saving = od_cost * w / short - lost - pen
                if saving > 1 and (best is None or saving > best["saving"]):
                    best = dict(i=i, w=w, due=due, payable=o["Triggered by"], lost=lost, pen=pen, od=od_cost * w / short, saving=saving)
        if not best: return res, assets, decisions, inflows
        a = assets.loc[best["i"]]
        cash = best["w"] * (1 + a["rate"] / 100 * (best["due"] - a["start"]).days / 365) - best["pen"]
        early.append(dict(ref=f"{a['ref']} early", party=f"{a['product']} used early", amount=round(cash),
                          expected_date=best["due"], actual_date=None, probability=1.0))
        left = float(a["amount"]) - best["w"]
        days = (a["maturity"] - a["start"]).days
        assets.loc[best["i"], ["amount", "interest", "maturity_value", "used_early"]] = [
            left, round(left * a["rate"] / 100 * days / 365), left + round(left * a["rate"] / 100 * days / 365), float(a["used_early"]) + best["w"]]
        assets.loc[best["i"], "used_for"] = (str(a["used_for"]) + ", " if a["used_for"] else "") + best["payable"]
        decisions.append(dict(asset=a["ref"], product=a["product"], payable=best["payable"], date=best["due"], amount=best["w"],
                              cash=round(cash), interest_lost=round(best["lost"]), penalty=round(best["pen"]),
                              od_interest_saved=round(best["od"]), saving=round(best["saving"])))
    return res, assets, decisions, inflows


def investments(products):
    """Products -> the matching engine's investment options (horizon in months -> working days)."""
    return [dict(name=p["name"], rate=p["rate"], min_wd=max(p["months"] * WD_PER_MONTH, 1),
                 max_wd=None if p.get("months_to") is None else max(p["months_to"] * WD_PER_MONTH, 1),
                 min_amt=p["min_lakh"] * 100000) for p in products]


def reminders(assets, recs, pays, today, lead=2, plan=()):
    """Everything to be told about today: money to redeem from a product (product's notify days before), assets
    inside their notify window, payables due soon, receivables due or late."""
    out = []
    for x in plan:
        if x.get("end") and x["end"] - dt.timedelta(days=x.get("notify", 0)) <= today <= x["end"]:
            out.append(dict(kind="redeem", ref=x["source"], party=x["product"], product=x["product"], amount=x["amount"],
                            date=x["end"], days=(x["end"] - today).days, purpose=x["purpose"]))
    for a in assets.to_dict("records") if len(assets) else []:
        if a["notify_on"] <= today <= a["maturity"]:
            out.append(dict(kind="asset", ref=a["ref"], party=a["party"], product=a["product"], amount=a["maturity_value"],
                            date=a["maturity"], days=(a["maturity"] - today).days))
    for p in pays.to_dict("records") if len(pays) else []:
        if p.get("paid_date") and not pd.isna(p["paid_date"]): continue
        d = (p["due_date"] - today).days
        if -30 <= d <= lead: out.append(dict(kind="pay", ref=p["ref"], party=p["party"], amount=p["amount"], date=p["due_date"], days=d))
    for r in recs.to_dict("records") if len(recs) else []:
        if r["actual_date"]: continue
        d = (r["expected_date"] - today).days
        if -30 <= d <= lead: out.append(dict(kind="receive", ref=r["ref"], party=r["party"], amount=r["amount"], date=r["expected_date"], days=d))
    return sorted(out, key=lambda x: x["days"])


REMINDERS_TAB = "Reminders"   # hidden: one line per planned redemption, for the e-mail script


def reminder_rows(plan):
    """Planned redemptions -> [notify on, redeem by, message] (dates as ISO text)."""
    def inr(v):                                    # Indian grouping: 10,00,000
        n = str(int(round(v))); head, tail = n[:-3], n[-3:]
        while len(head) > 2: tail, head = head[-2:] + "," + tail, head[:-2]
        return "₹" + (head + "," + tail if head else tail)
    return [[(x["end"] - dt.timedelta(days=x.get("notify", 0))).isoformat(), x["end"].isoformat(),
             f"🔁 Redeem {inr(x['amount'])} from {x['product']} by {x['end'].strftime('%d %b %Y')} ({x['purpose']})"]
            for x in plan if x.get("end")]


def write_reminders(book, rows):
    t = _tab(book, REMINDERS_TAB)
    if t is None:
        t = book.add_worksheet(REMINDERS_TAB, max(len(rows) + 50, 200), 3)
        try: book.batch_update({"requests": [{"updateSheetProperties": {"properties": {"sheetId": t.id, "hidden": True}, "fields": "hidden"}}]})
        except Exception: pass
    if t.row_count < len(rows) + 10: t.resize(rows=len(rows) + 100)
    t.batch_clear([f"A1:C{t.row_count}"])
    t.update(values=[["Notify On", "Redeem by", "Message"]] + rows, range_name="A1", value_input_option="USER_ENTERED")


EMAIL_SCRIPT = r"""// SmartTreasury: daily e-mail reminders (runs inside your Google sheet, no other service needed)
// 1) In the SmartTreasury - Data sheet: Extensions > Apps Script. 2) Paste this, click Save.
// 3) Choose the function "setup" at the top and click Run once; allow access. You get an e-mail every morning
//    when something needs attention (redemptions from products, payables, late receipts). To stop: Apps Script > Triggers > delete the trigger.
var LEAD_DAYS = 2;   // payables and receivables: remind this many days before the date

function setup() {
  ScriptApp.getProjectTriggers().forEach(function (t) { ScriptApp.deleteTrigger(t); });
  ScriptApp.newTrigger('sendReminders').timeBased().everyDays(1).atHour(8).create();
  sendReminders();
}

function sendReminders() {
  var sh = SpreadsheetApp.getActive().getSheetByName('Entries');
  if (!sh) return;
  var v = sh.getDataRange().getValues(), today = new Date(); today.setHours(0, 0, 0, 0);
  var day = function (d) { var x = new Date(d); x.setHours(0, 0, 0, 0); return Math.round((x - today) / 864e5); };
  var inr = function (n) { return '₹' + Number(n).toLocaleString('en-IN', {maximumFractionDigits: 0}); };
  var when = function (n) { return n === 0 ? 'today' : n === 1 ? 'tomorrow' : n < 0 ? (-n) + ' days ago' : 'in ' + n + ' days'; };
  var lines = [];
  for (var i = 1; i < v.length; i++) {
    var t = v[i][0], ref = v[i][1], party = v[i][2], amt = v[i][3], date = v[i][4], got = v[i][5];
    if (t === 'Payable' && !got && date instanceof Date && day(date) <= LEAD_DAYS && day(date) >= -30)
      lines.push('💸 Pay ' + party + ' ' + inr(amt) + ' (' + ref + ') ' + when(day(date)));
    if (t === 'Receivable' && !got && date instanceof Date && day(date) <= LEAD_DAYS && day(date) >= -30)
      lines.push((day(date) < 0 ? '⚠️ Still waiting for ' : '💰 Receive from ') + party + ' ' + inr(amt) + ' (' + ref + ') ' + when(day(date)));
  }
  var rs = SpreadsheetApp.getActive().getSheetByName('Reminders');      // money to redeem from products (written by the app)
  if (rs) rs.getDataRange().getValues().slice(1).forEach(function (r) {
    if (r[0] instanceof Date && r[1] instanceof Date && day(r[0]) <= 0 && day(r[1]) >= 0) lines.push(r[2] + ' (' + when(day(r[1])) + ')');
  });
  if (!lines.length) return;
  MailApp.sendEmail(Session.getEffectiveUser().getEmail(), 'SmartTreasury: ' + lines.length + ' reminder' + (lines.length > 1 ? 's' : '') + ' today',
                    lines.join('\n') + '\n\nOpen SmartTreasury for the full plan.');
}
"""
