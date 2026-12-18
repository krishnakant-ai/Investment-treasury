"""SmartTreasury Planner: the second dashboard. It uses the SAME Google sheet (SmartTreasury - Data) as the
first one, through two extra tabs:

  Entries   one row per receivable, payable or current asset (FD, bond ...), chosen in the Type column
  Products  up to 10 products: name, horizon in months, interest rate, notify days before maturity, minimum amount

Current assets pay back principal + interest on their maturity date; that money can fund payables. Idle cash is
parked in the highest-rate product whose horizon fits the time the money is idle."""
import datetime as dt
import pandas as pd
import google_io as gio

ENTRY_TAB, PRODUCTS_TAB = "Entries", "Products"
TYPES = ["Receivable", "Payable", "Asset"]
MAX_PRODUCTS = 10
WD_PER_MONTH = 21          # working days in a month, to compare a product's horizon with idle time

ENTRY_COLUMNS = [  # (header, note)
    ("Type", "Receivable, Payable or Asset (FD, bond ...)"),
    ("Ref", "Your reference, e.g. INV-101, PAY-7, FD-3"),
    ("Party", "Client (receivable), vendor (payable) or bank / issuer (asset)"),
    ("Product", "Assets only: which product (FD, bond ...). The list comes from the Products tab"),
    ("Amount", "Always a positive amount in INR. Type decides money in or out"),
    ("Date", "Receivable: expected date. Payable: due date. Asset: date it was invested"),
    ("Maturity Date", "Assets only, optional. Blank = Date + the product's horizon in months"),
    ("Rate %", "Assets only, optional. Blank = the product's rate"),
    ("Actual Date", "Receivables only: the date the money actually came in"),
    ("Probability", "Receivables only: YOUR value, 0 to 1. Leave blank to use Auto Probability"),
    ("Priority", "Payables only: 1 High, 2 Medium, 3 Low"),
    ("Auto Probability", "Filled automatically from the client's past payments (do not edit)"),
    ("Maturity", "Filled automatically for assets (do not edit)"),
    ("Notify On", "Filled automatically: maturity minus the product's notify days (do not edit)"),
]
ENTRY_HEADERS = [c for c, _ in ENTRY_COLUMNS]
PRODUCT_HEADERS = ["Product", "Horizon (months)", "Rate % p.a.", "Notify (days before)", "Minimum amount (INR lakh)"]

AUTO_PROB = ('=ARRAYFORMULA(IF(A2:A<>"Receivable","",IF(I2:I<>"","Received",'
             "IFERROR(VLOOKUP(TRIM(C2:C),'" + gio.PROB_TAB + "'!A:B,2,FALSE),\"New client\"))))")
MATURITY = ('=ARRAYFORMULA(IF(A2:A<>"Asset","",IF(G2:G<>"",G2:G,IF(F2:F="","",'
            "IFERROR(EDATE(F2:F,VLOOKUP(D2:D," + PRODUCTS_TAB + '!A:B,2,FALSE)),"")))))')
NOTIFY_ON = ('=ARRAYFORMULA(IF(M2:M="","",M2:M-IFERROR(VLOOKUP(D2:D,' + PRODUCTS_TAB + '!A:D,4,FALSE),0)))')

DEFAULT_PRODUCTS = [  # starting point only: the user edits names, horizons, rates and notify days on the dashboard
    dict(name="Liquid Fund", months=0, rate=6.0, notify=2, min_lakh=0),
    dict(name="Fixed Deposit", months=6, rate=7.0, notify=5, min_lakh=0),
    dict(name="Bond", months=12, rate=8.0, notify=8, min_lakh=0),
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
        out.append(dict(name=name[:40], months=max(int(num(p.get("months"))), 0), rate=rate,
                        notify=max(int(num(p.get("notify"))), 0), min_lakh=max(num(p.get("min_lakh")), 0)))
    return out


def write_products(book, products):
    t = _tab(book, PRODUCTS_TAB)
    if t is None:
        t = book.add_worksheet(PRODUCTS_TAB, 20, len(PRODUCT_HEADERS))
        try: book.batch_update({"requests": [{"updateSheetProperties": {"properties": {"sheetId": t.id, "hidden": True}, "fields": "hidden"}}]})
        except Exception: pass
    t.batch_clear([f"A1:E{max(t.row_count, 20)}"])
    t.update(values=[PRODUCT_HEADERS] + [[p["name"], p["months"], p["rate"], p["notify"], p["min_lakh"]] for p in products],
             range_name="A1", value_input_option="RAW")
    return t


def read_products(book):
    t = _tab(book, PRODUCTS_TAB)
    if t is None: return None
    vals = t.get_all_values(value_render_option="UNFORMATTED_VALUE")
    return clean_products([dict(name=r[0], months=r[1] if len(r) > 1 else 0, rate=r[2] if len(r) > 2 else None,
                                notify=r[3] if len(r) > 3 else 0, min_lakh=r[4] if len(r) > 4 else 0) for r in vals[1:] if r and r[0]])


def ensure_tabs(book):
    """Create the Entries and Products tabs the first time. -> (entries worksheet, products, created?)"""
    products = read_products(book)
    if products is None:
        products = [dict(p) for p in DEFAULT_PRODUCTS]
        write_products(book, products)
    ws, created = _tab(book, ENTRY_TAB), False
    if ws is None:
        ws = book.add_worksheet(ENTRY_TAB, gio.LAST_ROW, len(ENTRY_HEADERS)); created = True
        ws.update(values=[ENTRY_HEADERS], range_name="A1", value_input_option="RAW")
        try: _format_entries(ws)
        except Exception: pass
    ensure_formulas(ws)
    return ws, products, created


def ensure_formulas(ws):
    """The three automatic columns (L, M, N) are live formulas; put them back if they went missing."""
    try: cur = [str(ws.acell(f"{c}2", value_render_option="FORMULA").value or "") for c in "LMN"]
    except Exception: cur = ["", "", ""]
    for col, f, have in zip("LMN", (AUTO_PROB, MATURITY, NOTIFY_ON), cur):
        if have.replace(" ", "") != f.replace(" ", ""):
            ws.batch_clear([f"{col}2:{col}{gio.LAST_ROW}"])
            ws.update(values=[[f]], range_name=f"{col}2", value_input_option="USER_ENTERED")


def _format_entries(ws):
    sid, last = ws.id, gio.LAST_ROW
    rng = lambda c0, c1=None, r0=1, r1=last: dict(sheetId=sid, startRowIndex=r0, endRowIndex=r1, startColumnIndex=c0, endColumnIndex=c1 or c0 + 1)
    fmt = lambda c0, kind, pat: {"repeatCell": {"range": rng(c0), "cell": {"userEnteredFormat": {"numberFormat": {"type": kind, "pattern": pat}}},
                                                "fields": "userEnteredFormat.numberFormat"}}
    valid = lambda c0, cond, msg: {"setDataValidation": {"range": rng(c0), "rule": {"condition": cond, "strict": True, "inputMessage": msg, "showCustomUi": True}}}
    grey = lambda c0: {"repeatCell": {"range": rng(c0), "cell": {"userEnteredFormat": {"backgroundColor": {"red": .95, "green": .93, "blue": .86}}},
                                      "fields": "userEnteredFormat.backgroundColor"}}
    ws.spreadsheet.batch_update({"requests": [
        {"repeatCell": {"range": rng(0, len(ENTRY_HEADERS), 0, 1), "cell": {"userEnteredFormat": {
            "backgroundColor": {"red": .05, "green": .05, "blue": .05}, "horizontalAlignment": "CENTER",
            "textFormat": {"bold": True, "foregroundColor": {"red": .79, "green": .64, "blue": .15}}}},
            "fields": "userEnteredFormat(backgroundColor,textFormat,horizontalAlignment)"}},
        {"updateSheetProperties": {"properties": {"sheetId": sid, "gridProperties": {"frozenRowCount": 1}}, "fields": "gridProperties.frozenRowCount"}},
        fmt(4, "NUMBER", "#,##0"), fmt(5, "DATE", "dd-mmm-yyyy"), fmt(6, "DATE", "dd-mmm-yyyy"), fmt(7, "NUMBER", "0.00"),
        fmt(8, "DATE", "dd-mmm-yyyy"), fmt(9, "PERCENT", "0%"), fmt(11, "PERCENT", "0%"), fmt(12, "DATE", "dd-mmm-yyyy"), fmt(13, "DATE", "dd-mmm-yyyy"),
        valid(0, {"type": "ONE_OF_LIST", "values": [{"userEnteredValue": t} for t in TYPES]}, "Receivable, Payable or Asset"),
        valid(3, {"type": "ONE_OF_RANGE", "values": [{"userEnteredValue": f"={PRODUCTS_TAB}!A2:A{MAX_PRODUCTS + 1}"}]}, "Assets: pick a product"),
        valid(5, {"type": "DATE_IS_VALID"}, "A date"), valid(6, {"type": "DATE_IS_VALID"}, "Assets: maturity date (optional)"),
        valid(8, {"type": "DATE_IS_VALID"}, "Receivables: date the money came in"),
        valid(9, {"type": "NUMBER_BETWEEN", "values": [{"userEnteredValue": "0"}, {"userEnteredValue": "1"}]}, "0 to 1, e.g. 0.8"),
        valid(10, {"type": "ONE_OF_LIST", "values": [{"userEnteredValue": v} for v in "123"]}, "1 High, 2 Medium, 3 Low"),
        grey(11), grey(12), grey(13),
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
    rows = [r + [""] * (len(hdr) - len(r)) for r in vals[1:] if any(str(x).strip() for x in r[:11])]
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
            warns.append(f"Row {row}: Type must be Receivable, Payable or Asset"); continue
        if not amt or not date:
            warns.append(f"Row {row} ({ref}): needs an Amount and a Date"); continue
        amt = abs(amt)
        if kind == "Receivable":
            p = gio._num(g("Probability"))
            if p is not None and p > 1: p = p / 100
            recs.append(dict(ref=ref, party=party or ref, amount=amt, expected_date=date,
                             actual_date=gio._to_date(g("Actual Date")), probability=p))
        elif kind == "Payable":
            pr = gio._num(g("Priority"))
            pays.append(dict(ref=ref, party=party or ref, amount=amt, due_date=date, priority=int(pr) if pr in (1, 2, 3) else 2))
        else:
            prod = str(g("Product") or "").strip()
            info = P.get(prod.lower())
            mat = gio._to_date(g("Maturity Date")) or (add_months(date, info["months"]) if info and info["months"] else None)
            rate = gio._num(g("Rate %"))
            rate = rate if rate is not None else (info["rate"] if info else None)
            if not mat:
                warns.append(f"Row {row} ({ref}): asset needs a Maturity Date or a product with a horizon"); continue
            if rate is None:
                warns.append(f"Row {row} ({ref}): asset needs a Rate % or a product from the Products list"); continue
            days = max((mat - date).days, 0)
            interest = round(amt * rate / 100 * days / 365)
            notify = info["notify"] if info else 0
            assets.append(dict(ref=ref, party=party, product=prod or "—", amount=amt, start=date, maturity=mat, rate=rate,
                               interest=interest, maturity_value=amt + interest, notify_days=notify,
                               notify_on=mat - dt.timedelta(days=notify)))
    cols_r = ["ref", "party", "amount", "expected_date", "actual_date", "probability"]
    return (pd.DataFrame(recs, columns=cols_r), pd.DataFrame(pays, columns=["ref", "party", "amount", "due_date", "priority"]),
            pd.DataFrame(assets, columns=["ref", "party", "product", "amount", "start", "maturity", "rate", "interest",
                                          "maturity_value", "notify_days", "notify_on"]), warns)


def asset_inflows(assets: pd.DataFrame) -> pd.DataFrame:
    """Each asset = money in on its maturity date (principal + interest), certain (probability 1)."""
    return pd.DataFrame([dict(ref=a["ref"], party=f"{a['product']} maturity" + (f" ({a['party']})" if a["party"] else ""),
                              amount=a["maturity_value"], expected_date=a["maturity"], actual_date=None, probability=1.0)
                         for a in assets.to_dict("records")],
                        columns=["ref", "party", "amount", "expected_date", "actual_date", "probability"])


def investments(products):
    """Products -> the matching engine's investment options (horizon in months -> working days)."""
    return [dict(name=p["name"], rate=p["rate"], min_wd=max(p["months"] * WD_PER_MONTH, 1), max_wd=None,
                 min_amt=p["min_lakh"] * 100000) for p in products]


def reminders(assets, recs, pays, today, lead=2):
    """Everything to be told about today: assets inside their notify window, payables due soon, receivables due or late."""
    out = []
    for a in assets.to_dict("records") if len(assets) else []:
        if a["notify_on"] <= today <= a["maturity"]:
            out.append(dict(kind="asset", ref=a["ref"], party=a["party"], product=a["product"], amount=a["maturity_value"],
                            date=a["maturity"], days=(a["maturity"] - today).days))
    for p in pays.to_dict("records") if len(pays) else []:
        d = (p["due_date"] - today).days
        if -30 <= d <= lead: out.append(dict(kind="pay", ref=p["ref"], party=p["party"], amount=p["amount"], date=p["due_date"], days=d))
    for r in recs.to_dict("records") if len(recs) else []:
        if r["actual_date"]: continue
        d = (r["expected_date"] - today).days
        if -30 <= d <= lead: out.append(dict(kind="receive", ref=r["ref"], party=r["party"], amount=r["amount"], date=r["expected_date"], days=d))
    return sorted(out, key=lambda x: x["days"])


EMAIL_SCRIPT = r"""// SmartTreasury Planner: daily e-mail reminders (runs inside your Google sheet, no other service needed)
// 1) In the SmartTreasury - Data sheet: Extensions > Apps Script. 2) Paste this, click Save.
// 3) Choose the function "setup" at the top and click Run once; allow access. You get an e-mail every morning
//    when something needs attention. To stop: Apps Script > Triggers > delete the trigger.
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
    var t = v[i][0], ref = v[i][1], party = v[i][2], product = v[i][3], amt = v[i][4], date = v[i][5], got = v[i][8];
    var mat = v[i][12], notifyOn = v[i][13];
    if (t === 'Asset' && mat instanceof Date && notifyOn instanceof Date && day(notifyOn) <= 0 && day(mat) >= 0)
      lines.push('🏦 ' + product + ' ' + ref + (party ? ' (' + party + ')' : '') + ' matures ' + when(day(mat)) + ': ' + inr(amt) + ' + interest');
    if (t === 'Payable' && date instanceof Date && day(date) <= LEAD_DAYS && day(date) >= -30)
      lines.push('💸 Pay ' + party + ' ' + inr(amt) + ' (' + ref + ') ' + when(day(date)));
    if (t === 'Receivable' && !got && date instanceof Date && day(date) <= LEAD_DAYS && day(date) >= -30)
      lines.push((day(date) < 0 ? '⚠️ Still waiting for ' : '💰 Receive from ') + party + ' ' + inr(amt) + ' (' + ref + ') ' + when(day(date)));
  }
  if (!lines.length) return;
  MailApp.sendEmail(Session.getEffectiveUser().getEmail(), 'SmartTreasury: ' + lines.length + ' reminder' + (lines.length > 1 ? 's' : '') + ' today',
                    lines.join('\n') + '\n\nOpen the SmartTreasury Planner for the full plan.');
}
"""
