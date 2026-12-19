"""Logins for both websites, without Gmail sign-in.

* The advisor (NK Kothari) connects ONE Google account once. Its refresh token is kept in the Render setting
  GOOGLE_REFRESH_TOKEN, so the app can work in that Google Drive even while nobody is signed in.
* Every client's sheet is created in that Drive and shared with the client's Gmail (edit access).
* Client accounts (ID, password hash, Gmail, sheet) are kept in a hidden file in that Drive's app folder, which
  only SmartTreasury can read. Passwords are never stored, only salted hashes.
* The advisor logs in to Investment Treasury with ADMIN_USER / ADMIN_PASSWORD (or a password changed in the app)."""
import hmac, json, os, re, secrets, time
from werkzeug.security import check_password_hash, generate_password_hash

import google_io as gio

ACCOUNTS_NAME = "smarttreasury_accounts.json"
ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{2,29}$")
MAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
MIN_PW = 8
_HASH = "pbkdf2:sha256:600000"

_MEM = {"tok": None, "creds": None, "fid": None, "data": None, "t": 0.0, "fids": {}}
_FAILS = {}


class NotConnected(PermissionError):
    pass


# ---------------------------------------------------------------- the advisor's Google account
def refresh_token():
    return (os.getenv("GOOGLE_REFRESH_TOKEN") or "").strip() or (_MEM["tok"] or {}).get("refresh_token")


def remember_google(tok):
    """Right after the advisor connects Google: use the token until the server restarts (then the Render setting)."""
    _MEM["tok"], _MEM["creds"], _MEM["data"], _MEM["fid"], _MEM["fids"] = tok, None, None, None, {}


def connected():
    return bool(refresh_token())


def creds():
    """Google credentials of the advisor's account (refreshed automatically)."""
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    rt = refresh_token()
    if not rt:
        raise NotConnected("SmartTreasury is not connected to Google Drive yet. The NK Kothari admin must connect it first.")
    c = _MEM["creds"]
    if c is None or c.refresh_token != rt:
        body = next(iter(gio._client_config().values()))
        c = Credentials(None, refresh_token=rt, token_uri="https://oauth2.googleapis.com/token",
                        client_id=body["client_id"], client_secret=body["client_secret"], scopes=gio.SCOPES)
        _MEM["creds"] = c
    if not c.valid: c.refresh(Request())
    return c


def gclient():
    import gspread
    return gspread.authorize(creds())


def store(name):
    """A hidden JSON file in the advisor's app folder (remembers each file's id)."""
    st = gio.HiddenStore(creds(), _MEM["fids"].get(name), name=name)
    return st


def keep_fid(st):
    if st.fid: _MEM["fids"][st.name] = st.fid


# ---------------------------------------------------------------- account file
def load(fresh=False):
    if not fresh and _MEM["data"] is not None and time.time() - _MEM["t"] < 30: return _MEM["data"]
    st = store(ACCOUNTS_NAME)
    data, _e = st.get_json()
    keep_fid(st)
    data = data or {}
    data.setdefault("clients", {})
    _MEM["data"], _MEM["t"] = data, time.time()
    return data


def save(data):
    st = store(ACCOUNTS_NAME)
    st.put_json(data)
    keep_fid(st)
    _MEM["data"], _MEM["t"] = data, time.time()


def public(uid, c):
    return {"id": uid, "name": c.get("name"), "email": c.get("email"), "sheet_url": c.get("sheet_url"),
            "created": c.get("created"), "last_login": c.get("last_login"), "disabled": bool(c.get("disabled")),
            "must_change": bool(c.get("must_change"))}


def clean_id(uid):
    return str(uid or "").strip().lower()


def check_new(data, uid, email, password, name):
    if not str(name or "").strip(): raise ValueError("Enter your name or company name.")
    if not ID_RE.match(uid): raise ValueError("User ID: 3 to 30 letters or numbers (you can use . _ -), starting with a letter or number.")
    if uid in data["clients"] or uid == clean_id(os.getenv("ADMIN_USER", "admin")): raise ValueError("This User ID is taken. Choose another one.")
    if not MAIL_RE.match(str(email or "").strip()): raise ValueError("Enter the Gmail address to share your Google sheet with.")
    check_password(password)


def check_password(pw):
    pw = str(pw or "")
    if len(pw) < MIN_PW: raise ValueError(f"Password: at least {MIN_PW} characters.")
    if pw.isdigit() or pw.isalpha(): raise ValueError("Password: use both letters and numbers.")


def temp_password():
    return "-".join(secrets.token_hex(2) for _ in range(3))      # e.g. 3f9a-07c2-b1de


def hash_pw(pw):
    return generate_password_hash(pw, method=_HASH)


# ---------------------------------------------------------------- login checks
def _limited(key):
    now = time.time()
    fails = [t for t in _FAILS.get(key, []) if now - t < 900]
    _FAILS[key] = fails
    if len(fails) >= 8: raise PermissionError("Too many wrong passwords. Try again in 15 minutes.")


def _failed(key): _FAILS.setdefault(key, []).append(time.time())


def check_client(uid, password, ip=""):
    uid = clean_id(uid)
    _limited((ip, uid))
    c = load(fresh=True)["clients"].get(uid)
    if not c or not check_password_hash(c.get("pw", ""), str(password or "")):
        _failed((ip, uid)); raise PermissionError("Wrong User ID or password.")
    if c.get("disabled"): raise PermissionError("This account is switched off. Please contact NK Kothari.")
    return uid, c


def check_admin(user, password, ip=""):
    want_user = clean_id(os.getenv("ADMIN_USER", "admin"))
    _limited((ip, "#admin"))
    if clean_id(user) != want_user:
        _failed((ip, "#admin")); raise PermissionError("Wrong user or password.")
    stored = None
    if connected():
        try: stored = load().get("admin_pw")
        except Exception: stored = None
    if stored: ok = check_password_hash(stored, str(password or ""))
    else:
        env = os.getenv("ADMIN_PASSWORD") or ""
        if not env: raise PermissionError("Set ADMIN_PASSWORD in the Render Environment settings first.")
        ok = hmac.compare_digest(env.encode(), str(password or "").encode())
    if not ok:
        _failed((ip, "#admin")); raise PermissionError("Wrong user or password.")
    return want_user


# ---------------------------------------------------------------- client sheets (created in the advisor's Drive)
def share(sheet_id, email, name):
    from google.auth.transport.requests import AuthorizedSession
    s = AuthorizedSession(creds())
    r = s.post(f"https://www.googleapis.com/drive/v3/files/{sheet_id}/permissions",
               params={"sendNotificationEmail": "true",
                       "emailMessage": f"Hello {name}, this is your SmartTreasury sheet from NK Kothari. Enter your receivables, "
                                       "payables and assets here; your SmartTreasury dashboard reads it."},
               json={"role": "writer", "type": "user", "emailAddress": email.strip()}, timeout=30)
    if r.status_code >= 400:
        raise ValueError(f"Could not share the Google sheet with {email} (check the Gmail address): {r.json().get('error', {}).get('message', r.text)[:200]}")


def sheet_title(name, uid):
    return f"SmartTreasury - {str(name).strip()[:60]} ({uid})"
