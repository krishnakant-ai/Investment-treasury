"""Google side of SmartTreasury (local OR hosted):
   1) the sheet columns + sample rows
   2) writing headers / formats into a sheet, reading it back
   3) per-user Google sign-in; the demo sheet is created in the USER'S OWN Drive."""
from __future__ import annotations
import json, os, pathlib
import pandas as pd

BASE = pathlib.Path(__file__).resolve().parent            # the folder this file lives in
REDIRECT = os.getenv("OAUTH_REDIRECT", "http://localhost:8501/")
STORE = BASE / ".user_data"                                 # saved sign-ins (this computer only)
TAB, LAST_ROW = "Data", 2000
APPDATA = "https://www.googleapis.com/auth/drive.appdata"   # hidden app folder: only this app can see it
SCOPES = ["openid", "https://www.googleapis.com/auth/userinfo.email", "https://www.googleapis.com/auth/drive.file", APPDATA]
if REDIRECT.startswith("http://localhost"):
    os.environ.setdefault("OAUTHLIB_INSECURE_TRANSPORT", "1")   # plain http is fine on localhost
os.environ.setdefault("OAUTHLIB_RELAX_TOKEN_SCOPE", "1")

# ======================================================================= 1) columns + sample rows
# Receivable = POSITIVE amount, Payable = NEGATIVE amount
COLUMNS = [
    ("Ref",         "Unique id, e.g. INV-001 / PAY-001"),
    ("Party",       "Customer (receivable) or vendor (payable)"),
    ("Amount",      "Rupees. RECEIVABLE = positive, PAYABLE = negative"),
    ("Date",        "Receivable: expected date. Payable: due date"),
    ("Actual Date", "Receivables only: date money was received (blank until received)"),
    ("Probability", "Receivables only: YOUR value, 0 to 1 (e.g. 0.8 = 80%). Leave BLANK to use Auto Probability"),
    ("Priority",    "Payables only: 1 = High, 2 = Medium, 3 = Low"),
    ("Type",        "Auto-filled: Receivable / Payable (do not edit)"),
    ("Auto Probability", "Filled by the app from the client's past payments (do not edit). To change it, type your own value in Probability"),
]
INPUT_COLS = [c for c, _ in COLUMNS[:7]]
CR = 10_000_000
SAMPLE_ROWS = [  # Ref, Party, Amount, Date, Actual Date, Probability, Priority   (demo data)
    ["INV-001", "Alpha Traders",     2 * CR,    "2026-10-20", "2026-10-20", 0.90, ""],
    ["INV-002", "Sigma Retail",      4 * CR,    "2026-11-02", "2026-11-02", 0.85, ""],
    ["INV-003", "Delta Infra",       8 * CR,    "2026-11-10", "2026-11-10", 0.95, ""],
    ["INV-004", "Omega Industries",  3.5 * CR,  "2026-12-01", "2026-12-01", 0.90, ""],
    ["INV-005", "Beta Systems",      5 * CR,    "2027-03-14", "",           "",   ""],   # blank -> from history
    ["INV-006", "Gamma Exports",     9 * CR,    "2027-04-04", "",           "",   ""],   # blank -> from history
    ["PAY-001", "Salaries",         -1.5 * CR,  "2027-01-31", "", "", 1],
    ["PAY-002", "Office & Rent",    -2.5 * CR,  "2027-02-27", "", "", 2],
    ["PAY-003", "GST / Tax",        -3 * CR,    "2027-02-13", "", "", 1],
    ["PAY-004", "Raw Materials",    -6 * CR,    "2027-03-10", "", "", 2],
    ["PAY-005", "Capex Vendor",     -4 * CR,    "2027-04-15", "", "", 3],
]

# ---- History tab: past PAID invoices, used to calculate each client's payment probability
HISTORY_TAB = "History"
HISTORY_COLS = ["Ref", "Party", "Amount", "Expected Date", "Actual Date"]
SAMPLE_HISTORY = [
    ["H-101", "Beta Systems",  3 * CR,   "2026-04-10", "2026-04-10"],
    ["H-102", "Beta Systems",  2 * CR,   "2026-06-12", "2026-06-16"],
    ["H-103", "Beta Systems",  4 * CR,   "2026-08-05", "2026-08-06"],
    ["H-104", "Beta Systems",  2.5 * CR, "2026-10-15", "2026-10-15"],
    ["H-105", "Beta Systems",  3 * CR,   "2026-12-02", "2026-12-04"],
    ["H-201", "Gamma Exports", 6 * CR,   "2026-05-20", "2026-05-22"],
    ["H-202", "Gamma Exports", 7 * CR,   "2026-07-08", "2026-07-16"],
    ["H-203", "Gamma Exports", 5 * CR,   "2026-09-10", "2026-09-11"],
    ["H-204", "Gamma Exports", 8 * CR,   "2026-11-12", "2026-11-17"],
    ["H-205", "Gamma Exports", 6 * CR,   "2026-11-30", "2026-12-03"],
]


# ======================================================================= 2) sheet setup / read
def setup_sheet(ws, with_sample=False):
    """Write headers (+ sample rows). Then nice-to-have formatting; a formatting problem never blocks the sheet."""
    ws.update(values=[[c for c, _ in COLUMNS]], range_name="A1", value_input_option="USER_ENTERED")
    ws.update(values=[['=ARRAYFORMULA(IF(C2:C="","",IF(C2:C>0,"Receivable","Payable")))']],
              range_name="H2", value_input_option="USER_ENTERED")
    if with_sample:
        # only not-yet-received examples: received rows would go straight into the user's saved history
        ws.update(values=[r for r in SAMPLE_ROWS if not r[4]], range_name="A2", value_input_option="USER_ENTERED")
    try:
        _format_sheet(ws)
    except Exception as e:                       # cosmetic only
        return f"Sheet works, but formatting was skipped ({type(e).__name__})"
    return ""


def _format_sheet(ws):
    sid = ws.id

    def rng(c0, c1=None, r0=1, r1=LAST_ROW):
        return dict(sheetId=sid, startRowIndex=r0, endRowIndex=r1, startColumnIndex=c0, endColumnIndex=c1 or c0 + 1)

    def fmt(c0, kind, pattern):
        return {"repeatCell": {"range": rng(c0), "cell": {"userEnteredFormat": {"numberFormat": {"type": kind, "pattern": pattern}}},
                               "fields": "userEnteredFormat.numberFormat"}}

    def colour(cond, rgb):
        return {"addConditionalFormatRule": {"index": 0, "rule": {"ranges": [rng(2)], "booleanRule": {
            "condition": cond, "format": {"textFormat": {"foregroundColor": rgb}}}}}}

    def valid(c0, cond, msg):
        return {"setDataValidation": {"range": rng(c0), "rule": {"condition": cond, "strict": True, "inputMessage": msg, "showCustomUi": True}}}

    ws.spreadsheet.batch_update({"requests": [
        {"repeatCell": {"range": rng(0, len(COLUMNS), 0, 1), "cell": {"userEnteredFormat": {
            "backgroundColor": {"red": .1, "green": .2, "blue": .35}, "horizontalAlignment": "CENTER",
            "textFormat": {"bold": True, "foregroundColor": {"red": 1, "green": 1, "blue": 1}}}},
            "fields": "userEnteredFormat(backgroundColor,textFormat,horizontalAlignment)"}},
        {"updateSheetProperties": {"properties": {"sheetId": sid, "gridProperties": {"frozenRowCount": 1}},
                                   "fields": "gridProperties.frozenRowCount"}},
        fmt(2, "NUMBER", "#,##0;-#,##0"), fmt(3, "DATE", "dd-mmm-yyyy"), fmt(4, "DATE", "dd-mmm-yyyy"), fmt(5, "PERCENT", "0%"), fmt(8, "PERCENT", "0%"),
        colour({"type": "NUMBER_GREATER", "values": [{"userEnteredValue": "0"}]}, {"red": .05, "green": .5, "blue": .2}),
        colour({"type": "NUMBER_LESS", "values": [{"userEnteredValue": "0"}]}, {"red": .8, "green": .1, "blue": .1}),
        valid(3, {"type": "DATE_IS_VALID"}, "Expected date (receivable) or due date (payable)"),
        valid(4, {"type": "DATE_IS_VALID"}, "Only when money is actually received"),
        valid(5, {"type": "NUMBER_BETWEEN", "values": [{"userEnteredValue": "0"}, {"userEnteredValue": "1"}]}, "0 to 1, e.g. 0.85"),
        valid(6, {"type": "ONE_OF_LIST", "values": [{"userEnteredValue": v} for v in "123"]}, "1 High, 2 Medium, 3 Low"),
        {"updateDimensionProperties": {"range": {"sheetId": sid, "dimension": "COLUMNS", "startIndex": 0, "endIndex": 9},
                                       "properties": {"pixelSize": 130}, "fields": "pixelSize"}},
    ]})


def setup_history(ws, with_sample=False):
    ws.update(values=[HISTORY_COLS], range_name="A1", value_input_option="USER_ENTERED")
    if with_sample:
        ws.update(values=SAMPLE_HISTORY, range_name="A2", value_input_option="USER_ENTERED")
    try:
        sid = ws.id
        def rng(c0, r0=1, r1=LAST_ROW, c1=None):
            return dict(sheetId=sid, startRowIndex=r0, endRowIndex=r1, startColumnIndex=c0, endColumnIndex=c1 or c0 + 1)
        ws.spreadsheet.batch_update({"requests": [
            {"repeatCell": {"range": rng(0, 0, 1, len(HISTORY_COLS)), "cell": {"userEnteredFormat": {
                "backgroundColor": {"red": .1, "green": .2, "blue": .35},
                "textFormat": {"bold": True, "foregroundColor": {"red": 1, "green": 1, "blue": 1}}}},
                "fields": "userEnteredFormat(backgroundColor,textFormat)"}},
            {"updateSheetProperties": {"properties": {"sheetId": sid, "gridProperties": {"frozenRowCount": 1}},
                                       "fields": "gridProperties.frozenRowCount"}},
            *[{"repeatCell": {"range": rng(i), "cell": {"userEnteredFormat": {"numberFormat": {"type": "DATE", "pattern": "dd-mmm-yyyy"}}},
                              "fields": "userEnteredFormat.numberFormat"}} for i in (3, 4)],
            {"repeatCell": {"range": rng(2), "cell": {"userEnteredFormat": {"numberFormat": {"type": "NUMBER", "pattern": "#,##0"}}},
                            "fields": "userEnteredFormat.numberFormat"}},
        ]})
    except Exception:
        pass                                     # cosmetic only


def ensure_history_tab(book, with_sample=False):
    """Return the History worksheet, creating it (with headers) if this sheet doesn't have one yet."""
    try:
        return book.worksheet(HISTORY_TAB)
    except Exception:
        ws = book.add_worksheet(title=HISTORY_TAB, rows=LAST_ROW, cols=len(HISTORY_COLS))
        setup_history(ws, with_sample)
        return ws


# Column names people use for the same thing (matched without case / spaces)
_ALIASES = {"Ref": ["ref", "invoice", "invoiceno", "invoicenumber", "billno", "id"],
            "Party": ["party", "client", "customer", "name", "clientname", "customername"],
            "Amount": ["amount", "value", "invoiceamount", "amt"],
            "Expected Date": ["expecteddate", "date", "duedate", "expected", "invoiceduedate"],
            "Actual Date": ["actualdate", "receiveddate", "paiddate", "paymentdate", "actual", "datereceived"]}


def norm_history(raw: pd.DataFrame | None):
    """Any table of past payments -> (clean DataFrame with HISTORY_COLS, rows skipped).
    Needs at least a client name, an expected date and the date money actually came in."""
    if raw is None or raw.empty: return pd.DataFrame(columns=HISTORY_COLS), 0
    look = {str(c).strip().lower().replace(" ", "").replace("_", "").replace(".", ""): c for c in raw.columns}
    pick = {k: next((look[a] for a in al if a in look), None) for k, al in _ALIASES.items()}
    missing = [k for k in ("Party", "Expected Date", "Actual Date") if pick[k] is None]
    if missing: raise ValueError("The file needs these columns: Party, Expected Date, Actual Date. Missing: " + ", ".join(missing))
    rows, skipped = [], 0
    for _, r in raw.iterrows():
        party = str(r[pick["Party"]]).strip() if pd.notna(r[pick["Party"]]) else ""
        e, a = _to_date(r[pick["Expected Date"]]), _to_date(r[pick["Actual Date"]])
        if not (party and e and a):
            skipped += 1; continue
        ref = str(r[pick["Ref"]]).strip() if pick["Ref"] is not None and pd.notna(r[pick["Ref"]]) else ""
        amt = _num(r[pick["Amount"]]) if pick["Amount"] is not None else None
        rows.append({"Ref": ref, "Party": party, "Amount": float(abs(amt)) if amt else None, "Expected Date": e, "Actual Date": a})
    return pd.DataFrame(rows, columns=HISTORY_COLS), skipped


def _hkey(r):
    if str(r["Ref"]).strip(): return ("ref", str(r["Ref"]).strip().lower())
    return ("row", str(r["Party"]).strip().lower(), str(r["Expected Date"]), str(r["Actual Date"]), str(r["Amount"]))


def merge_history(old: pd.DataFrame, new: pd.DataFrame) -> pd.DataFrame:
    """Saved history + new rows. Same Ref (or same client, dates and amount) is kept once, newest wins."""
    both = pd.concat([d for d in (old, new) if d is not None and len(d)] or [pd.DataFrame(columns=HISTORY_COLS)], ignore_index=True)
    if both.empty: return pd.DataFrame(columns=HISTORY_COLS)
    both["_k"] = both.apply(_hkey, axis=1)
    both = both.drop_duplicates("_k", keep="last").drop(columns="_k")
    return both.sort_values(["Expected Date", "Party"]).reset_index(drop=True)


def parse_history(raw: pd.DataFrame | None) -> pd.DataFrame:
    """History rows (any layout norm_history accepts) -> ref, party, expected_date, actual_date for the engine."""
    cols = ["ref", "party", "expected_date", "actual_date"]
    try: h, _ = norm_history(raw)
    except ValueError: return pd.DataFrame(columns=cols)
    return pd.DataFrame({"ref": h["Ref"], "party": h["Party"], "expected_date": h["Expected Date"],
                         "actual_date": h["Actual Date"]}, columns=cols)


def combine_history(hist: pd.DataFrame, recs: pd.DataFrame) -> pd.DataFrame:
    """History tab + receivables already received in the Data tab (no double counting by Ref)."""
    paid = recs[recs["actual_date"].notna()][["ref", "party", "expected_date", "actual_date"]] if len(recs) else None
    parts = [d for d in (hist, paid) if d is not None and len(d)]
    if not parts: return pd.DataFrame(columns=["ref", "party", "expected_date", "actual_date"])
    h = pd.concat(parts, ignore_index=True)
    with_ref = h[h["ref"] != ""].drop_duplicates("ref", keep="last")
    return pd.concat([with_ref, h[h["ref"] == ""]], ignore_index=True)


def load_sheet(ws) -> pd.DataFrame:
    return pd.DataFrame(ws.get_all_records(value_render_option="UNFORMATTED_VALUE", expected_headers=[]))


def _to_date(v):
    if v is None or v == "" or (isinstance(v, float) and pd.isna(v)): return None
    if isinstance(v, (int, float)): return (pd.Timestamp("1899-12-30") + pd.Timedelta(days=float(v))).date()   # Sheets serial
    t = pd.to_datetime(v, errors="coerce", dayfirst=not str(v)[:4].isdigit())
    return None if pd.isna(t) else t.date()


def _num(v):
    if isinstance(v, (int, float)): return v
    try: return float(str(v).replace(",", "").replace("₹", "").strip())
    except ValueError: return None


def split_book(raw: pd.DataFrame):
    """Sheet rows -> (receivables, payables, warnings).  +ve Amount = receivable, -ve Amount = payable."""
    warns, recs, pays = [], [], []
    raw = raw.rename(columns={c: str(c).strip() for c in raw.columns})
    missing = [c for c in INPUT_COLS if c not in raw.columns]
    if missing:
        return pd.DataFrame(), pd.DataFrame(), [f"Missing columns: {', '.join(missing)}. Use 'Repair columns' in the sidebar."]
    for i, r in raw.iterrows():
        row = i + 2
        amt = _num(r["Amount"])
        if amt is None or amt == 0:
            if str(r["Ref"]).strip(): warns.append(f"Row {row} ({r['Ref']}): empty/zero/invalid Amount, skipped")
            continue
        dt = _to_date(r["Date"])
        if dt is None:
            warns.append(f"Row {row} ({r['Ref']}): missing Date, skipped"); continue
        base = dict(ref=str(r["Ref"]).strip() or f"ROW-{row}", party=str(r["Party"]).strip())
        if amt > 0:
            p = _num(r["Probability"])                # None (blank) -> calculated from client history
            if p is not None and p > 1: p = p / 100
            recs.append({**base, "amount": amt, "expected_date": dt, "actual_date": _to_date(r["Actual Date"]), "probability": p})
        else:
            pr = _num(r["Priority"])
            pays.append({**base, "amount": -amt, "due_date": dt, "priority": int(pr) if pr in (1, 2, 3) else 2})
    return (pd.DataFrame(recs, columns=["ref", "party", "amount", "expected_date", "actual_date", "probability"]),
            pd.DataFrame(pays, columns=["ref", "party", "amount", "due_date", "priority"]), warns)


# ======================================================================= 3) Google sign-in (per user)
# LOCAL : OAuth client JSON file next to App.py, sign-ins remembered in .user_data (this computer only).
# HOSTED: OAuth client id/secret come from the host's Secrets; tokens live ONLY in the visitor's session.
_HOSTED = {"client": None, "redirect": None}


def configure_hosted(client_id: str, client_secret: str, redirect_uri: str):
    _HOSTED["client"] = {"web": {"client_id": client_id.strip(), "client_secret": client_secret.strip(),
                                 "auth_uri": "https://accounts.google.com/o/oauth2/auth",
                                 "token_uri": "https://oauth2.googleapis.com/token",
                                 "redirect_uris": [redirect_uri.strip()]}}
    _HOSTED["redirect"] = redirect_uri.strip()


def is_hosted() -> bool: return _HOSTED["client"] is not None
def redirect_uri() -> str: return _HOSTED["redirect"] or REDIRECT


def scan_json_files():
    """Every .json file next to this code, with what kind it is (local mode)."""
    out = []
    for p in sorted(BASE.glob("*.json")):
        try: d = json.loads(p.read_text(encoding="utf-8-sig"))
        except Exception: out.append((p.name, "not valid JSON")); continue
        kind = ("oauth-web" if "web" in d else "oauth-desktop" if "installed" in d
                else "service-account" if d.get("type") == "service_account" else "unknown")
        out.append((p.name, kind))
    return out


def find_client_file():
    good = [n for n, k in scan_json_files() if k in ("oauth-web", "oauth-desktop")]
    if "oauth_client.json" in good: return BASE / "oauth_client.json"
    return BASE / good[0] if good else None


def _client_config() -> dict:
    if is_hosted(): return _HOSTED["client"]
    f = find_client_file()
    if f is None: raise FileNotFoundError("oauth_client.json not found next to App.py")
    return json.loads(f.read_text(encoding="utf-8-sig"))


def oauth_status() -> dict:
    """Plain-language checklist shown on the sign-in screen."""
    if is_hosted():
        body = _HOSTED["client"]["web"]
        lines = ["✅ Hosted mode: Google settings read from the host's Secrets",
                 "✅ client_id looks right" if body["client_id"].endswith(".apps.googleusercontent.com")
                 else "❌ client_id in Secrets does not look like a Google client id",
                 f"➡ This exact address must be listed under 'Authorized redirect URIs' in Google Cloud: {redirect_uri()}"]
        return dict(ok=bool(body["client_id"]) and bool(body["client_secret"]), lines=lines, files=[])
    lines, files = [f"📁 Folder: {BASE}"], scan_json_files()
    f = find_client_file()
    if f is None:
        lines.append("❌ No OAuth client file found in this folder.")
        for n, k in files:
            if k == "service-account":
                lines.append(f"❌ '{n}' is a SERVICE ACCOUNT key. That is the wrong file for this app.")
        lines.append("➡ Google Cloud → APIs & Services → Credentials → open your OAuth client (type: Web application) → "
                     "Download JSON → save it in this folder as  oauth_client.json")
        return dict(ok=False, lines=lines, files=files)
    d = json.loads(f.read_text(encoding="utf-8-sig"))
    body = d.get("web") or d.get("installed") or {}
    lines.append(f"✅ Using OAuth client file: {f.name}  ({'web' if 'web' in d else 'desktop'} type)")
    lines.append("✅ client_id looks right" if str(body.get("client_id", "")).endswith(".apps.googleusercontent.com")
                 else "❌ client_id inside the file does not look like a Google client id")
    if "web" in d:
        uris = body.get("redirect_uris", [])
        lines.append(f"✅ Redirect address {redirect_uri()} is registered" if redirect_uri() in uris
                     else f"⚠ The file does not list {redirect_uri()}. Add it under 'Authorized redirect URIs' in Google Cloud, then download the JSON again.")
    ok = bool(body.get("client_id")) and bool(body.get("client_secret"))
    if not ok: lines.append("❌ client_id / client_secret missing in the file")
    return dict(ok=ok, lines=lines, files=files)


def _flow():
    from google_auth_oauthlib.flow import Flow
    return Flow.from_client_config(_client_config(), scopes=SCOPES, redirect_uri=redirect_uri(),
                                   autogenerate_code_verifier=False)


def login_url() -> str:
    url, _ = _flow().authorization_url(access_type="offline", prompt="consent", include_granted_scopes="true")
    return url


# ---- remembered sign-ins: LOCAL ONLY (a public server must never keep other people's tokens)
def _file(email): return STORE / (email.lower().replace("/", "_") + ".json")
def _read(email):
    try: return json.loads(_file(email).read_text())
    except Exception: return {}
def _write(email, data):
    STORE.mkdir(exist_ok=True); _file(email).write_text(json.dumps(data))
def known_users():
    if is_hosted() or not STORE.exists(): return []
    return sorted(p.stem for p in STORE.glob("*.json"))
def forget(email):
    try: _file(email).unlink()
    except Exception: pass


def finish_login(code: str):
    """Trade the ?code= Google sent back for tokens. Returns (email, token_dict)."""
    import requests
    f = _flow(); f.fetch_token(code=code)
    c = f.credentials
    r = requests.get("https://www.googleapis.com/oauth2/v3/userinfo", headers={"Authorization": f"Bearer {c.token}"}, timeout=15)
    r.raise_for_status()
    email, tok = r.json()["email"].lower(), json.loads(c.to_json())
    if not is_hosted():
        data = _read(email); data["creds"] = tok; _write(email, data)
    return email, tok


def _creds(email, tok=None):
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    if tok is None:
        tok = _read(email).get("creds")
        if not tok: raise PermissionError("Not signed in yet.")
    c = Credentials.from_authorized_user_info(tok, SCOPES)
    if not c.valid:
        c.refresh(Request())
        if not is_hosted():
            data = _read(email); data["creds"] = json.loads(c.to_json()); _write(email, data)
    return c


SHEET_NAME = "SmartTreasury - Data"


def _find_sheet(gc, name=SHEET_NAME):
    """Newest non-trashed spreadsheet with this name that THIS user's grant can see (the app's own files)."""
    q = f'mimeType="application/vnd.google-apps.spreadsheet" and name="{name}" and trashed=false'
    r = gc.http_client.request("get", "https://www.googleapis.com/drive/v3/files",
                               params={"q": q, "orderBy": "modifiedTime desc", "pageSize": 1, "fields": "files(id,name)"})
    files = r.json().get("files", [])
    return files[0]["id"] if files else None


HISTORY_BOOK = "SmartTreasury - Client History"   # older versions kept past payments in this visible sheet
HIDDEN_NAME = "smarttreasury_past_payments.json"  # now: a file in the user's hidden Drive app folder
SETTINGS_NAME = "smarttreasury_settings.json"     # the user's settings (investment options, rates...), same hidden folder


def gclient(email: str, tok=None):
    import gspread
    return gspread.authorize(_creds(email, tok))


def _open(gc, sid, name):
    for candidate in (sid, None):
        try:
            sid2 = candidate or _find_sheet(gc, name)
            if sid2: return gc.open_by_key(sid2)
        except Exception:
            continue
    return None


def user_sheet(gc, sid=None):
    """Open this user's Data sheet from THEIR Drive, or create it there on first sign-in.
    -> (data worksheet, old History tab or None, created, url, note)"""
    book = _open(gc, sid, SHEET_NAME)
    if book:
        try: old = book.worksheet(HISTORY_TAB)
        except Exception: old = None
        return book.worksheet(TAB), old, False, book.url, ""
    book = gc.create(SHEET_NAME)
    ws = book.sheet1; ws.update_title(TAB)
    note = setup_sheet(ws, with_sample=False)        # starts empty: only the user's own data, no examples
    return ws, None, True, book.url, note


def read_store(ws) -> pd.DataFrame:
    if ws is None: return pd.DataFrame(columns=HISTORY_COLS)
    vals = ws.get_all_values(value_render_option="UNFORMATTED_VALUE")
    if len(vals) < 2: return pd.DataFrame(columns=HISTORY_COLS)
    h, _ = norm_history(pd.DataFrame(vals[1:], columns=vals[0]).replace("", None))
    return h


class HiddenStore:
    """Past payments kept in the user's HIDDEN Google Drive app folder. It does not show up in Drive,
    Sheets or search, and only SmartTreasury can read it. One small JSON file per user."""
    API, UP = "https://www.googleapis.com/drive/v3/files", "https://www.googleapis.com/upload/drive/v3/files"

    def __init__(self, creds, fid=None, name=None):
        from google.auth.transport.requests import AuthorizedSession
        self.s, self.fid, self.name = AuthorizedSession(creds), fid, name or HIDDEN_NAME

    @staticmethod
    def _check(r):
        if r.status_code in (401, 403) and ("scope" in r.text.lower() or "permission" in r.text.lower()):
            raise PermissionError("SmartTreasury needs one new Google permission to keep your past payments privately. Please sign in again.")
        r.raise_for_status()
        return r

    def find(self):
        if not self.fid:
            r = self._check(self.s.get(self.API, params={"spaces": "appDataFolder", "pageSize": 1, "fields": "files(id)",
                                                         "q": f"name='{self.name}' and trashed=false"}, timeout=30))
            files = r.json().get("files", [])
            self.fid = files[0]["id"] if files else None
        return self.fid

    def get_json(self):
        """-> (stored JSON or None, does the file exist yet?)"""
        if not self.find(): return None, False
        r = self.s.get(f"{self.API}/{self.fid}", params={"alt": "media"}, timeout=60)
        if r.status_code == 404:                     # remembered id is stale: look it up again once
            self.fid = None
            if not self.find(): return None, False
            r = self.s.get(f"{self.API}/{self.fid}", params={"alt": "media"}, timeout=60)
        return self._check(r).json(), True

    def put_json(self, obj):
        body = json.dumps(obj).encode()
        if not self.find():
            r = self._check(self.s.post(self.API, json={"name": self.name, "parents": ["appDataFolder"],
                                                        "mimeType": "application/json"}, params={"fields": "id"}, timeout=30))
            self.fid = r.json()["id"]
        self._check(self.s.patch(f"{self.UP}/{self.fid}", params={"uploadType": "media"}, data=body,
                                 headers={"Content-Type": "application/json"}, timeout=60))

    def load(self):
        """-> (past payments DataFrame, does the file exist yet?)"""
        empty = pd.DataFrame(columns=HISTORY_COLS)
        data, exists = self.get_json()
        if not exists: return empty, False
        rows = (data or {}).get("rows", [])
        if not rows: return empty, True
        h, _ = norm_history(pd.DataFrame(rows, columns=HISTORY_COLS))
        return h, True

    def save(self, hist: pd.DataFrame):
        iso = lambda d: d.isoformat() if d is not None and not pd.isna(d) else None
        rows = [[str(r["Ref"] or ""), r["Party"], None if r["Amount"] is None or pd.isna(r["Amount"]) else float(r["Amount"]),
                 iso(r["Expected Date"]), iso(r["Actual Date"])] for r in hist.to_dict("records")]
        self.put_json({"version": 1, "columns": HISTORY_COLS, "rows": rows})


def old_visible_history(gc):
    """Past payments from the visible 'SmartTreasury - Client History' sheet an older version made -> (DataFrame or None, file id)."""
    try:
        sid = _find_sheet(gc, HISTORY_BOOK)
        if not sid: return None, None
        return read_store(gc.open_by_key(sid).sheet1), sid
    except Exception:
        return None, None


def trash_file(creds, fid):
    """Move a file this app created to the Drive bin (the user can still restore it for 30 days)."""
    from google.auth.transport.requests import AuthorizedSession
    try: AuthorizedSession(creds).patch(f"{HiddenStore.API}/{fid}", json={"trashed": True}, timeout=30)
    except Exception: pass


TYPE_FORMULA = '=ARRAYFORMULA(IF(C2:C="","",IF(C2:C>0,"Receivable","Payable")))'


def fix_type_column(ws, raw: pd.DataFrame):
    """The Type formula lives in H2; deleting row 2 deletes it. Put it back when the column is empty."""
    if raw.empty: return False
    if "Type" in raw.columns and raw["Type"].astype(str).str.strip().ne("").any(): return False
    ws.update(values=[[TYPE_FORMULA]], range_name="H2", value_input_option="USER_ENTERED")
    return True


PROB_TAB = "Client Probability"   # hidden tab: one line per client (name, probability), no past payment rows
AUTO_FORMULA = ('=ARRAYFORMULA(IF(C2:C="","",IF(C2:C<0,"",IF(E2:E<>"","Received",'
                "IFERROR(VLOOKUP(TRIM(B2:B),'" + PROB_TAB + "'!A:B,2,FALSE),\"New client\")))))")


def ensure_auto_formula(ws):
    """Auto Probability (column I) is a live formula: it shows the client's probability as soon as a name is typed."""
    letter = chr(65 + len(COLUMNS) - 1)
    try: cur = str(ws.acell(f"{letter}2", value_render_option="FORMULA").value or "")
    except Exception: cur = ""
    if cur.replace(" ", "") == AUTO_FORMULA.replace(" ", ""): return False
    ws.batch_clear([f"{letter}2:{letter}{LAST_ROW}"])
    ws.update(values=[["Auto Probability"]], range_name=f"{letter}1", value_input_option="RAW")
    ws.update(values=[[AUTO_FORMULA]], range_name=f"{letter}2", value_input_option="USER_ENTERED")
    write_auto_prob(ws, pd.DataFrame(columns=["Auto Probability"]), [], format_only=True)
    return True


def write_prob_table(book, rows):
    """rows: [(client, probability)] -> the hidden 'Client Probability' tab used by the Auto Probability formula."""
    try: t = book.worksheet(PROB_TAB)
    except Exception:
        t = book.add_worksheet(PROB_TAB, max(len(rows) + 50, 200), 2)
        try: book.batch_update({"requests": [{"updateSheetProperties": {"properties": {"sheetId": t.id, "hidden": True}, "fields": "hidden"}}]})
        except Exception: pass
    if t.row_count < len(rows) + 10: t.resize(rows=len(rows) + 100)
    t.batch_clear([f"A1:B{t.row_count}"])
    t.update(values=[["Client", "Probability"]] + [[c, float(p)] for c, p in rows], range_name="A1", value_input_option="RAW")


def write_auto_prob(ws, raw: pd.DataFrame, values: list, format_only=False):
    """Column I 'Auto Probability' of the Data tab. Writes only when something changed."""
    col = "Auto Probability"
    have = [] if col not in raw.columns else [("" if v is None or (isinstance(v, float) and pd.isna(v)) else v) for v in raw[col]]
    same = col in raw.columns and len(have) == len(values) and all(
        (round(float(a), 2) == round(float(b), 2)) if isinstance(a, (int, float)) and isinstance(b, (int, float)) else str(a) == str(b)
        for a, b in zip(have, values))
    letter = chr(65 + len(COLUMNS) - 1)
    if not format_only:
        if same: return False
        ws.update(values=[[col]] + [[v] for v in values], range_name=f"{letter}1", value_input_option="RAW")
    if True:                                       # header look + % format on the whole column (rows may have moved)
        try:
            sid, c0 = ws.id, len(COLUMNS) - 1
            ws.spreadsheet.batch_update({"requests": [
                {"repeatCell": {"range": dict(sheetId=sid, startRowIndex=0, endRowIndex=1, startColumnIndex=c0, endColumnIndex=c0 + 1),
                                "cell": {"userEnteredFormat": {"backgroundColor": {"red": .1, "green": .2, "blue": .35}, "horizontalAlignment": "CENTER",
                                                               "textFormat": {"bold": True, "foregroundColor": {"red": 1, "green": 1, "blue": 1}}}},
                                "fields": "userEnteredFormat(backgroundColor,textFormat,horizontalAlignment)"}},
                {"repeatCell": {"range": dict(sheetId=sid, startRowIndex=1, endRowIndex=LAST_ROW, startColumnIndex=c0, endColumnIndex=c0 + 1),
                                "cell": {"userEnteredFormat": {"numberFormat": {"type": "PERCENT", "pattern": "0%"},
                                                               "backgroundColor": {"red": .95, "green": .93, "blue": .86}}},
                                "fields": "userEnteredFormat(numberFormat,backgroundColor)"}},
                {"updateDimensionProperties": {"range": {"sheetId": sid, "dimension": "COLUMNS", "startIndex": c0, "endIndex": c0 + 1},
                                               "properties": {"pixelSize": 140}, "fields": "pixelSize"}}]})
            ws.update_note(f"{letter}1", dict(COLUMNS)[col])
        except Exception:
            pass                                   # cosmetic only
    return True